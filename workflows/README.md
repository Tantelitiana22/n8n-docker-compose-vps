# Workflows n8n

Chaque workflow est versionné dans son propre dossier sous `workflows/<workflow-name>/` :

```text
workflows/<workflow-name>/
├── config.json      # Manifeste de déploiement (tags, environnements, placeholders)
├── workflow.json    # Export JSON n8n sanitisé (sans secrets)
├── README.md        # Guide de configuration propre au workflow
└── templates/       # Ressources annexes optionnelles (CSV, schémas...)
```

## Workflows disponibles

| Dossier | Description | Guide |
| --- | --- | --- |
| `data-engineering-prospecting` | Veille quotidienne missions freelance & signaux hors marché Data Engineering (FR + EN) | [README](data-engineering-prospecting/README.md) |

## Déployer / valider un workflow

Voir le guide complet du CLI CI/CD dans [`scripts/README.md`](../scripts/README.md) :

```bash
python3 scripts/n8n_deploy.py list
python3 scripts/n8n_deploy.py validate data-engineering-prospecting
python3 scripts/n8n_deploy.py deploy data-engineering-prospecting --env local --dry-run
```
