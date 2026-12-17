# Design — Workflow n8n de veille et prospection freelance Data Engineering

**Date** : 2026-12-17  
**Fichier workflow cible** : [`workflows/data-engineering-prospecting/workflow.json`](../../workflows/data-engineering-prospecting/workflow.json)  
**Cible d'exécution** : Stack locale `n8n-server` (`n8n` + `n8n-runner` externe + `searxng` interne à `http://searxng:8080`)

---

## 1. Objectif et contexte technique

Automatiser quotidiennement (à **08h00**, fuseau `Europe/Paris`) la veille d'opportunités freelance en Data Engineering sur le marché **FR + Europe / Remote (FR + EN)** :
1. Collecter à la fois des **missions publiées** et des **signaux hors marché** sans coût d'API de recherche (via `searxng` local et des flux RSS / Google News, avec un slot Webhook prêt pour brancher Apify, Tavily ou un scraper externe).
2. Normaliser, pré-filtrer et **dédoublonner contre Google Sheets avant d'appeler le LLM** afin de ne consommer aucun token sur des URLs déjà traitées.
3. Qualifier, scorer et structurer chaque opportunité via **OpenRouter** (`HTTP Request` + `response_format: { type: "json_schema", strict: true }`, modèle par défaut `google/gemini-2.5-flash`).
4. Enrichir prudemment les décideurs via une mini-passe SearXNG publique sur l'entreprise (sans jamais inventer de nom ni d'e-mail).
5. Alimenter un tableau de bord **Google Sheets à 2 onglets** (`Opportunités` et `Contacts`) via **Service Account** (`googleApi`, `n8n-andrianarivo@aurora-terratalk-project.iam.gserviceaccount.com`) en mode `append` uniquement sur nouveaux IDs pour préserver les statuts de prospection manuels.

> **Contrainte d'exécution (`n8n-runner` externe)** : Dans `docker-compose.yml`, `N8N_RUNNERS_MODE=external` isole les nœuds `Code` sans exposer les modules Node natifs (`crypto`, etc.). Tous les nœuds `Code` JavaScript embarquent donc une implémentation SHA-256 en pur JS, sans `require()` ni `import`.

---

## 2. Architecture globale en 6 zones

```mermaid
flowchart TD
    T1["Schedule Trigger (08h00)"] --> CFG["Config & Queries"]
    T2["Manual Trigger (Test)"] --> CFG

    CFG --> EQ1["Expand Mission Queries"] --> SX1["SearXNG - Missions Publiées"] --> EX1["Extract SearXNG Missions"]
    CFG --> EQ2["Expand Off-Market Queries"] --> SX2["SearXNG - Signaux Hors Marché"] --> EX2["Extract SearXNG Off-Market"]
    CFG --> ERSS["Expand RSS Feeds"] --> RSS["RSS - Google News Data & Cloud"] --> EX3["Extract RSS Items"]
    CFG --> RGS["Read Existing Opportunites (Google Sheets)"]

    EX1 --> MS["Merge All Sources"]
    EX2 --> MS
    EX3 --> MS
    WH["Webhook - Sources Externes (Optionnel, disabled)"] -.->|"Branchement futur"| NORM

    MS --> NORM["Normalize & Prefilter (SHA-256 + Stack)"]
    NORM --> MDEDUP["Merge Candidates & Existing IDs"]
    RGS --> MDEDUP

    MDEDUP --> FNEW["Filter New Candidates & Batch (5)"]
    FNEW --> IFNEW{"Has New Candidates?"}
    IFNEW -- "false" --> SUM["Build Run Summary"]
    IFNEW -- "true" --> OR1["OpenRouter - Qualify & Score"] --> PARSE["Parse & Validate AI JSON"]

    PARSE --> IFQ{"Has Qualified Opportunities?"}
    IFQ -- "false" --> SUM
    IFQ -- "true" --> PCS["Prepare Contact Search"] --> SXC["SearXNG - Contact Signals"] --> PCR["Prepare Contact Refinement"]

    PCR --> IFC{"Has Contact Snippets?"}
    IFC -- "true" --> OR2["OpenRouter - Refine Contacts"] --> ARC["Apply Refined Contacts"]
    IFC -- "false" --> ARC

    ARC --> FOPP["Format Opportunites Rows"] --> GS1["Append Opportunites (Google Sheets)"] --> SUM
    ARC --> FCTC["Flatten Contacts Rows"] --> IFCTC{"Has Contacts?"}
    IFCTC -- "true" --> GS2["Append Contacts (Google Sheets)"]
    SUM --> AL1["Send Daily Summary (Optionnel, disabled)"]

    ERR["Error Trigger"] --> FERR["Format Error Alert"] --> AL2["Send Error Alert (Optionnel, disabled)"]
```

---

## 3. Sources de collecte & mots-clés cibles

### 3.1 Stack technique cible (recherche, pré-filtrage, scoring, tags)
- **Cloud & Lakehouse** : Azure (`Data Factory`, `Synapse`, `Microsoft Fabric`, `ADLS`), GCP (`BigQuery`, `Dataflow`, `Cloud Composer`, `Airflow`, `GCS`), `Databricks`, `Unity Catalog`, `Apache Spark`, `PySpark`, `Delta Lake`, `Apache Iceberg`.
- **Transformation & orchestration** : `dbt`, `Apache Airflow`, `Dagster`.
- **IaC & DevOps** : `Terraform`, `GitLab CI`, `GitHub Actions`, `Docker`, `CI/CD data`.
- **Langages & pratiques** : `Python`, `SQL`, `DataOps`, gouvernance des données, qualité des données, migration / modernisation de plateformes data, cadrage / architecture data.

### 3.2 Distinction « Mission publiée » vs « Hors marché »
- **Missions publiées (6 requêtes SearXNG FR + EN)** : ciblent les plateformes et appels d'offres freelance (`Free-Work`, `Malt`, `Comet`, `Collective`, missions freelance/contract Europe) croisés avec la stack cible.
- **Signaux hors marché (6 requêtes SearXNG FR + EN)** : ciblent les indices de besoin indirect (recrutements multiples ou anciens en Data/Analytics Engineering sur Welcome to the Jungle, Lever, Greenhouse, Ashby ; annonces de migration vers Databricks, Unity Catalog, Azure Fabric/Synapse ou GCP BigQuery ; refonte plateforme data, mise en place dbt/Terraform/CI-CD).
- **Flux RSS Google News (4 flux FR + EN)** : capturent l'actualité récente sur les migrations cloud/lakehouse et projets data structurants en France et en Europe.
- **Slot Webhook externe** (`Webhook - Sources Externes (Optionnel)`) : désactivé par défaut sur le canvas, prêt à recevoir des payloads JSON depuis Apify, Tavily, un flux Malt RSS ou un scraper maison en le reliant directement à `Normalize & Prefilter`.

---

## 4. Normalisation, pré-dédoublonnage & contrat JSON IA

### 4.1 Canonisation et hash déterministe
`Normalize & Prefilter` nettoie chaque URL (`utm_*`, `fbclid`, `gclid`, `ref`, `trk`, fragment `#`, slash final) et calcule en SHA-256 pur JS :
- `id_opportunite = "opp_" + sha256(canonical_url).slice(0, 16)`
- Dédoublonnage intra-run sur `id_opportunite`, filtrage des résultats sans mot-clé Data/Cloud/Freelance, tri par richesse de signaux stack et plafond configurable (`max_candidates_per_run = 30`).

### 4.2 Pré-dédoublonnage avant OpenRouter
`Read Existing Opportunites` lit l'onglet `Opportunités` en une seule requête (`alwaysOutputData: true`, `onError: continueRegularOutput` pour supporter un onglet vide au premier lancement). `Filter New Candidates` exclut tout `id_opportunite` déjà présent avant de former des lots de **5 candidats** pour OpenRouter.

### 4.3 Contrat JSON strict OpenRouter & règles anti-hallucination
L'appel `OpenRouter - Qualify & Score` impose `response_format: { type: "json_schema", strict: true }` avec :
- `id_opportunite` (chaîne)
- `type_opportunite` : `"Mission publiée"` | `"Hors marché"`
- `entreprise` (chaîne, `"Non précisée"` si absente)
- `titre_ou_signal`
- `stack_detectee` (tableau de chaînes normalisées)
- `score_pertinence` (entier `1` à `10`)
- `resume_besoin`
- `angle_approche_freelance` (pour le hors marché : justification explicite du signal + angle concret tel que renfort migration, mise en place CI/CD/Terraform/dbt, audit/cadrage)
- `contacts_cibles` : tableau d'objets `{ nom, role, priorite ("Haute"|"Moyenne"), pertinence, piste_recherche, message_prospection }`
- `source_url`, `date_detection`

**Garde-fous appliqués en aval (`Parse & Validate AI JSON`)** :
- Restauration forcée de `id_opportunite`, `source_url` et `date_detection` depuis le candidat d'entrée (le LLM ne peut jamais altérer un identifiant ni une URL).
- Remplacement de tout `nom` vide/ambigu par `"À identifier / vérifier"`.
- Isolement par lot en cas de réponse invalide, puis filtrage `score_pertinence >= 6`.

---

## 5. Enrichissement contacts & schéma Google Sheets

### 5.1 Mini-passe SearXNG publique sur les contacts
Pour chaque opportunité retenue avec une entreprise identifiée, `SearXNG - Contact Signals` recherche publiquement `"<entreprise>" ("Head of Data" OR "VP Data" OR "Data Engineering Manager" OR "Lead Data Engineer" OR "CTO")`.  
`Prepare Contact Refinement` émet **toujours 1 seul item** (`_has_refinement: true|false`) afin d'éviter tout blocage de synchronisation sur les branches `IF`. Si des snippets sont trouvés, `OpenRouter - Refine Contacts` met à jour `contacts_cibles` uniquement avec les noms explicitement présents pour cette entreprise dans les snippets.

### 5.2 Schéma Google Sheets (2 onglets)
1. **`Opportunités`** (13 colonnes, statut initial `"À prospecter"`) :
   `id_opportunite`, `date_detection`, `statut`, `type_opportunite`, `score_pertinence`, `entreprise`, `titre_ou_signal`, `stack_detectee`, `resume_besoin`, `angle_approche_freelance`, `nb_contacts`, `source_url`, `notes_suivi`
2. **`Contacts`** (14 colonnes, statut initial `"À contacter"`, `id_contact = "ctc_" + sha256(id_opportunite|role|nom).slice(0, 16)`) :
   `id_contact`, `id_opportunite`, `entreprise`, `type_opportunite`, `score_pertinence`, `statut_contact`, `priorite`, `nom`, `role`, `pertinence`, `piste_recherche`, `message_prospection`, `source_url`, `date_detection`

Le mode `append` garantit que les statuts et notes saisis manuellement dans Google Sheets ne sont jamais écrasés.

---

## 6. Résilience, alertes et validation

- **Tolérance aux pannes** : tous les nœuds SearXNG, RSS et lecture Google Sheets utilisent `onError: continueRegularOutput`, timeouts courts (`15s` collecte, `60s` OpenRouter) et retries automatiques.
- **Alerting optionnel** : `Build Run Summary` + `Send Daily Summary (Optionnel)` et `Error Trigger` + `Send Error Alert (Optionnel)` (désactivés par défaut, prêts pour Slack/Discord).
- **Vérification automatisée** : la suite [`tests/validate-workflow.mjs`](../../tests/validate-workflow.mjs) valide la structure JSON du workflow, la cohérence exacte des colonnes CSV et l'exécution réelle de chaque nœud `Code` JS (normalisation, SHA-256, pré-dédoublonnage, validation JSON IA, enrichissement contacts, mise à plat et idempotence).
