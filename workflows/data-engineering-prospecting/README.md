# Guide d'installation — Workflow Veille & Prospection Data Engineering

Ce dossier contient le workflow n8n complet et les modèles Google Sheets pour automatiser la veille quotidienne (08h00 `Europe/Paris`) de missions freelance et de signaux hors marché en Data Engineering (FR + Europe / Remote).

## Fichiers fournis

- [`workflow.json`](workflow.json) : workflow n8n complet prêt à déployer/importer (6 zones commentées par *Sticky Notes*).
- [`config.json`](config.json) : manifeste de déploiement CI/CD (tags, profils `local`/`dev`/`prod`, mapping des placeholders).
- [`templates/opportunites-headers.csv`](templates/opportunites-headers.csv) : en-têtes exacts de l'onglet **`Opportunités`**.
- [`templates/contacts-headers.csv`](templates/contacts-headers.csv) : en-têtes exacts de l'onglet **`Contacts`**.

---

## Prérequis

1. Stack Docker démarrée avec `n8n`, `n8n-runner` et `searxng` actifs :
   ```bash
   docker compose up -d
   docker compose ps
   ```
   > Le nœud SearXNG utilise l'URL interne Docker `http://searxng:8080/search` avec le format JSON déjà activé dans [searxng-settings.yml](../../searxng-settings.yml).
2. Une clé API [OpenRouter](https://openrouter.ai) (modèle par défaut : `google/gemini-2.5-flash`).
3. Un Service Account Google Cloud (`n8n-andrianarivo@aurora-terratalk-project.iam.gserviceaccount.com`) avec l'API **Google Sheets API** activée sur le projet `aurora-terratalk-project`.

---

## Étape 1 — Créer le tableau de bord Google Sheets et partager l'accès

1. Créez une nouvelle feuille Google Sheets (ex. `Prospection Freelance Data Engineering`) dans un dossier Google Drive dédié.
2. Créez deux onglets nommés **exactement** :
   - `Opportunités` → importez [`templates/opportunites-headers.csv`](templates/opportunites-headers.csv) en ligne 1 (`Fichier > Importer > Remplacer la feuille actuelle`).
   - `Contacts` → importez [`templates/contacts-headers.csv`](templates/contacts-headers.csv) en ligne 1.
3. **Partagez le dossier Google Drive** (ou directement la feuille) en mode **Éditeur** avec :
   `n8n-andrianarivo@aurora-terratalk-project.iam.gserviceaccount.com`
4. Copiez l'ID du document depuis l'URL Google Sheets :
   `https://docs.google.com/spreadsheets/d/<GOOGLE_SHEET_ID>/edit`

> [!TIP]
> Ne modifiez pas l'orthographe des en-têtes : les nœuds `Append Opportunites` et `Append Contacts` utilisent `autoMapInputData`.

---

## Étape 2 — Configurer les credentials dans n8n

Dans l'interface n8n (`http://localhost:5678` → **Credentials**), créez deux credentials :

1. **OpenRouter (`Header Auth`)** :
   - Type : **Header Auth** (`httpHeaderAuth`)
   - Nom recommandé : `OpenRouter API Key (Header Auth)`
   - **Name** : `Authorization`
   - **Value** : `Bearer sk-or-v1-...` (votre clé OpenRouter)
2. **Google Sheets (`Google Service Account API`)** :
   - Type : **Google Service Account API** (`googleApi`)
   - Nom recommandé : `Google Service Account (n8n-andrianarivo)`
   - **Service Account Email** : `n8n-andrianarivo@aurora-terratalk-project.iam.gserviceaccount.com`
   - **Private Key** : collez la valeur `private_key` de votre clé JSON GCP (sans activer *Impersonate a User*, qui est réservé à Google Workspace).

---

## Étape 3 — Déployer via le CLI (recommandé) ou importer manuellement

### Option A — Déploiement automatisé via `scripts/n8n_deploy.py`

1. Générez une clé API dans n8n (**Settings → n8n API**) et exportez `N8N_API_KEY` (et optionnellement `DATA_ENG_GOOGLE_SHEET_ID`, `N8N_CRED_GOOGLE_SA_ID`, `N8N_CRED_OPENROUTER_ID` dans `.env`).
2. Prévisualisez puis déployez par simple nom de dossier :
   ```bash
   python3 scripts/n8n_deploy.py deploy data-engineering-prospecting --env local --dry-run
   python3 scripts/n8n_deploy.py deploy data-engineering-prospecting --env local
   ```
   *(Les credentials déjà configurés dans l'UI n8n sont préservés lors des mises à jour.)*

### Option B — Import manuel dans l'UI n8n

1. Dans n8n, cliquez sur **+ Workflow** → menu `...` → **Import from File...** → sélectionnez [`workflow.json`](workflow.json).
2. Ouvrez le nœud **`Config & Queries`** et remplacez :
   - `google_sheet_id`: `'REPLACE_WITH_YOUR_GOOGLE_SHEET_ID'` par votre ID Google Sheets.
   - *(Optionnel)* `openrouter_model` / `openrouter_contact_model` (défaut : `'google/gemini-2.5-flash'`).
   - *(Optionnel)* `min_score_pertinence` (défaut : `6`), `max_candidates_per_run` (défaut : `30`).
3. Associez vos credentials dans les nœuds suivants :
   - **Google Service Account (`googleApi`)** :
     - `Read Existing Opportunites`
     - `Append Opportunites (Google Sheets)`
     - `Append Contacts (Google Sheets)`
   - **OpenRouter (`Header Auth`)** :
     - `OpenRouter - Qualify & Score`
     - `OpenRouter - Refine Contacts`
4. Sauvegardez le workflow, puis activez-le (toggle **Active**) une fois le smoke test validé.

---

## Étape 4 — Smoke test (avant activation quotidienne)

1. Cliquez sur **Test workflow** (déclenche `Manual Trigger (Test)`).
2. Vérifiez que :
   - `SearXNG - Missions Publiées` et `SearXNG - Signaux Hors Marché` retournent des résultats JSON.
   - `OpenRouter - Qualify & Score` retourne un JSON valide conforme au schéma.
   - Des lignes apparaissent dans `Opportunités` (statut `"À prospecter"`) et `Contacts` (statut `"À contacter"`).
3. Relancez **immédiatement** un second **Test workflow** :
   - Vérifiez que `Has New Candidates?` part sur la branche `false` (ou uniquement sur de nouvelles URLs), garantissant **0 doublon** dans Google Sheets et **0 token OpenRouter gaspillé** sur les opportunités déjà traitées.

---

## Étape 5 — Personnalisation & extensions futures

- **Changer de modèle LLM** : modifiez `openrouter_model` dans `Config & Queries` (ex. `google/gemini-2.5-pro`, `anthropic/claude-sonnet-4.5`).
- **Ajuster les requêtes ou mots-clés stack** : éditez `stack_keywords`, `searxng_mission_queries`, `searxng_offmarket_queries` et `rss_feeds` dans `Config & Queries`.
- **Activer les notifications Slack / Discord** :
  1. Renseignez `alert_webhook_url` dans `Config & Queries` et dans `Format Error Alert`.
  2. Activez `Send Daily Summary (Optionnel)` et `Send Error Alert (Optionnel)`.
  3. Dans **Workflow Settings**, sélectionnez ce workflow comme **Error Workflow**.
- **Brancher de nouvelles sources (Apify, Tavily, scraper Malt/LinkedIn)** : activez `Webhook - Sources Externes (Optionnel)` et reliez-le à `Normalize & Prefilter` en envoyant des items `{ titre, description, source_url, entreprise_brute, categorie_hint }`.
- **Enrichissement contacts avancé (Apollo, Dropcontact, Hunter)** : remplacez ou complétez le nœud `SearXNG - Contact Signals` par un appel HTTP Request vers votre API d'enrichissement B2B avant `Prepare Contact Refinement`.
