# Design — Processus CI/CD, structure de dossiers et CLI Python de déploiement n8n

**Date** : 2026-12-17  
**CLI cible** : [`scripts/n8n_deploy.py`](../../scripts/n8n_deploy.py)  
**Pipeline CI/CD** : [`.github/workflows/deploy-n8n-workflow.yml`](../../.github/workflows/deploy-n8n-workflow.yml)

---

## 1. Objectif

Permettre de stocker chaque workflow n8n dans un dossier versionné autonome sous `workflows/<workflow-name>/` et de le valider, déployer (ou récupérer depuis l'UI n8n) aussi bien en local qu'en CI/CD par simple nom de dossier :

```bash
python3 scripts/n8n_deploy.py deploy data-engineering-prospecting --env prod
```

---

## 2. Structure des dossiers

```text
n8n-server/
├── environments/
│   ├── local.json                # Défauts locaux non secrets (http://localhost:5678)
│   ├── dev.json                  # Profil dev/staging (N8N_URL / N8N_API_KEY)
│   └── prod.json                 # Profil production (default_active: true)
├── workflows/
│   ├── README.md                 # Index des workflows et convention de dossier
│   └── data-engineering-prospecting/
│       ├── config.json           # Manifeste de déploiement (tags, env, placeholders)
│       ├── workflow.json         # Export JSON sanitisé (aucun secret)
│       ├── README.md             # Guide propre au workflow
│       └── templates/            # Ressources annexes (CSV, schémas...)
├── scripts/
│   ├── README.md                 # Guide CLI & configuration GitHub Environments
│   └── n8n_deploy.py             # CLI Python 3 zéro-dépendance (stdlib uniquement)
├── .github/workflows/
│   └── deploy-n8n-workflow.yml   # Validation PR + déploiement workflow_dispatch
└── tests/
    ├── validate-workflow.mjs     # Validation structurelle & fonctionnelle JS
    └── test_n8n_deploy.py        # Tests CLI + serveur mock API REST n8n
```

---

## 3. Schéma des fichiers de configuration

### 3.1 Profil d'environnement (`environments/<env>.json`)
Contient uniquement des paramètres non secrets :
- `name`, `description`
- `base_url` (optionnel, ex. `http://localhost:5678` pour `local`)
- `base_url_env` (nom de variable d'environnement, ex. `N8N_URL` ou `N8N_LOCAL_URL` ; `N8N_URL` reste toujours prioritaire si défini)
- `api_key_env` (défaut `N8N_API_KEY`)
- `default_active` (`false` en `local`/`dev`, `true` en `prod`)
- `timeout_seconds` (`30`)

### 3.2 Manifeste par workflow (`workflows/<name>/config.json`)
- `name` : identifiant du dossier / workflow.
- `description` : résumé court.
- `workflow_file` : fichier JSON (défaut `workflow.json`).
- `tags` : liste de tags à synchroniser sur l'instance n8n.
- `credentials` : table `{ "<PLACEHOLDER>": { "env": "ENV_VAR_NAME", "required": false, "description": "..." } }`.
- `variables` : table `{ "<PLACEHOLDER>": { "env": "ENV_VAR_NAME", "required": false, "description": "..." } }` avec surcharges optionnelles non secrètes dans `environments.<env>.variables`.
- `environments` : réglages par environnement (`active`, `workflow_id` optionnel).

---

## 4. Spécification du CLI (`scripts/n8n_deploy.py`)

Le script utilise uniquement la bibliothèque standard Python 3 (`urllib.request`, `json`, `argparse`, `pathlib`, `difflib`) et l'API REST publique officielle de n8n (`/api/v1`) avec l'en-tête `X-N8N-API-KEY`. Il charge `.env` si présent sans jamais écraser les variables déjà exportées dans le shell/CI.

### Commandes
1. **`list`** : liste tous les workflows valides sous `workflows/` avec leurs tags et environnements configurés.
2. **`validate <workflow> [--env <env>] [--allow-missing-env]`** :
   - Valide JSON, structure de nœuds (`name`, `type`, `typeVersion`), intégrité des connexions et absence de secrets fuités (`sk-or-v1-*`, `GOCSPX-*`, `BEGIN PRIVATE KEY`, JWT Bearer).
   - Vérifie les variables/credentials `required: true` si `--env` est précisé.
3. **`deploy <workflow> --env <env> [--dry-run] [--activate|--deactivate] [--overwrite-placeholders]`** :
   - Résout le workflow distant par `environments.<env>.workflow_id` (si renseigné) ou par correspondance exacte sur `name` (avec pagination `nextCursor` et échec explicite si doublon de nom sur le serveur).
   - Substitue les `variables` et `credentials`. Si le workflow existe déjà et qu'un credential placeholder n'est pas résolu localement, **préserve l'ID réel configuré dans n8n** par `(node.name, cred_type)` pour ne pas casser les credentials saisis manuellement dans l'UI.
   - Filtre le payload selon le contrat strict `/api/v1/workflows` (`name`, `nodes`, `connections`, `settings` avec liste blanche des clés officielles, sans `id`/`active`/`versionId`/`meta`/`tags`/`availableInMCP`).
   - En `--dry-run` : affiche l'action (`CREATE` / `UPDATE`), un diff unifié concis, les tags et l'état d'activation sans muter n8n.
   - En exécution réelle : `POST` ou `PUT`, synchronisation des tags (`/api/v1/tags` + `PUT /api/v1/workflows/{id}/tags`), puis `/activate` ou `/deactivate`.
4. **`pull <workflow> --env <env> [--workflow-id <id>] [--dry-run]`** :
   - Récupère le workflow depuis n8n, supprime les champs serveur volatils (`id`, `active`, `createdAt`, `updatedAt`, `versionId`, `meta`, `shared`, `activeVersion`, `triggerCount`, `isArchived`, `pinData`), et **re-sanitise** les valeurs connues (variables résolues et IDs de credentials) vers leurs placeholders `REPLACE_WITH_*` pour garder un historique Git propre.

---

## 5. Pipeline GitHub Actions & Tests

- **`.github/workflows/deploy-n8n-workflow.yml`** :
  - Sur `pull_request` (`workflows/**`, `environments/**`, `scripts/**`, `tests/**`) : exécute les tests unitaires Python, les tests Node.js et `n8n_deploy.py validate` sur chaque workflow.
  - Sur `workflow_dispatch` : prend `workflow`, `environment` (`dev` | `prod`), `dry_run` (défaut `true`) et `activation` (`from-config` | `activate` | `deactivate`), scopés sur l'Environment GitHub correspondant.
- **`tests/test_n8n_deploy.py`** : suite `unittest` avec serveur HTTP mock `/api/v1` vérifiant `list`, `validate`, détection de secrets, `--dry-run`, `CREATE`, `UPDATE` idempotent avec préservation des credentials distants, échec sur doublon de nom, et round-trip `pull` sanitisé.
