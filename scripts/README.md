# CLI de déploiement CI/CD n8n (`n8n_deploy.py`)

Outil Python 3 **zéro dépendance** (bibliothèque standard uniquement) pour lister, valider, déployer et récupérer des workflows n8n organisés par dossier.

---

## Prérequis : générer une clé API n8n

1. Ouvrez votre instance n8n (ex. `http://localhost:5678`).
2. Allez dans **Settings → n8n API → Create an API key**.
3. Exportez la clé dans votre shell ou ajoutez-la dans `.env` (jamais commitée) :
   ```bash
   export N8N_API_KEY="n8n_api_..."
   ```

---

## Commandes disponibles

### 1. Lister les workflows versionnés
```bash
python3 scripts/n8n_deploy.py list
```

### 2. Valider un workflow localement (hors ligne)
Vérifie le JSON, les connexions entre nœuds, l'absence de secrets fuités et les variables requises pour un environnement :
```bash
python3 scripts/n8n_deploy.py validate data-engineering-prospecting
python3 scripts/n8n_deploy.py validate data-engineering-prospecting --env local
```

### 3. Prévisualiser un déploiement (`--dry-run`)
Compare le dossier local avec l'instance n8n cible sans modifier quoi que ce soit :
```bash
python3 scripts/n8n_deploy.py deploy data-engineering-prospecting --env local --dry-run
```

### 4. Déployer (création ou mise à jour idempotente)
```bash
python3 scripts/n8n_deploy.py deploy data-engineering-prospecting --env local
python3 scripts/n8n_deploy.py deploy data-engineering-prospecting --env prod --activate
```
- **Préservation automatique des credentials** : si une variable de credential (`N8N_CRED_*`) n'est pas définie, une mise à jour (`UPDATE`) conserve automatiquement les IDs de credentials déjà configurés dans l'UI n8n (sauf si `--overwrite-placeholders` est passé).

### 5. Récupérer les modifications faites dans l'UI n8n (`pull`)
Exporte le workflow depuis n8n vers `workflows/<name>/workflow.json`, supprime les métadonnées serveur volatiles et **re-sanitise** les valeurs d'environnement/credentials en placeholders `REPLACE_WITH_*` :
```bash
python3 scripts/n8n_deploy.py pull data-engineering-prospecting --env local
```

---

## Ajouter un nouveau workflow en 30 secondes

1. Créez un dossier `workflows/mon-nouveau-workflow/`.
2. Exportez son JSON depuis n8n dans `workflows/mon-nouveau-workflow/workflow.json` (remplacez d'éventuels secrets par des placeholders `REPLACE_WITH_*`).
3. Créez `workflows/mon-nouveau-workflow/config.json` sur le modèle de [`workflows/data-engineering-prospecting/config.json`](../workflows/data-engineering-prospecting/config.json).
4. Validez et déployez :
   ```bash
   python3 scripts/n8n_deploy.py validate mon-nouveau-workflow
   python3 scripts/n8n_deploy.py deploy mon-nouveau-workflow --env local --dry-run
   ```

---

## Configuration GitHub Actions (`.github/workflows/deploy-n8n-workflow.yml`)

Dans votre dépôt GitHub (**Settings → Environments**), créez les environnements `dev` et `prod` (avec protection/approbation optionnelle sur `prod`) :
- **Environment Variable** : `N8N_URL` (ex. `https://n8n.mon-domaine.com`)
- **Environment Secrets** : `N8N_API_KEY`, plus les variables déclarées dans `config.json` (`N8N_CRED_GOOGLE_SA_ID`, `N8N_CRED_OPENROUTER_ID`, `DATA_ENG_GOOGLE_SHEET_ID`, `DATA_ENG_ALERT_WEBHOOK_URL`).

Déclenchez ensuite le déploiement depuis l'onglet **Actions → Deploy n8n Workflow → Run workflow** en indiquant uniquement le nom du dossier et l'environnement.
