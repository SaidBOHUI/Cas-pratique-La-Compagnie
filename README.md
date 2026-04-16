# Ops Assistant — Pipeline IA pour opérations aériennes

Prototype d'assistant opérationnel orchestré par **n8n** : ingestion de données JSON (vols + incidents), stockage Postgres, analyse LLM, alertes Slack.

## Architecture

```
JSON data → n8n (orchestration) → Postgres → FastAPI → Claude LLM → Slack
```

## Stack

| Composant | Techno | Rôle |
|-----------|--------|------|
| Base de données | PostgreSQL 16 | Stockage vols, incidents, insights IA |
| API | FastAPI (Python 3.12) | Endpoints ops + analyse LLM |
| Orchestration | n8n | Pipeline ETL + alertes |
| LLM | Claude (Anthropic API) | Classification d'incidents |
| Alertes | Slack Webhooks | Notifications ops |

## Démarrage rapide (local)

```bash
cp .env.example .env
# Éditer .env avec vos clés
docker compose up -d
# API disponible sur http://localhost:8000
# Health check : http://localhost:8000/health
```

## Endpoints API

| Méthode | Route | Auth | Description |
|---------|-------|------|-------------|
| GET | `/health` | Non | Health check |
| GET | `/ops/summary` | Non | Dashboard : retards + incidents par route |
| POST | `/ai/analyze` | `X-API-Key` | Analyse LLM d'un incident |

## Structure du repo

```
├── api/
│   ├── main.py           # Application FastAPI
│   ├── requirements.txt
│   └── Dockerfile
├── db/
│   ├── schema.sql        # Schéma Postgres (3 tables + index)
│   ├── queries.sql        # Requêtes opérationnelles
│   └── seed.sql          # Données de test
├── n8n/
│   └── workflow.json     # Workflow n8n exporté
├── docs/
│   ├── ai_logic.md       # Prompt engineering + stratégie IA
│   └── architecture.md   # Choix d'architecture
├── docker-compose.yml    # Dev local
└── .env.example
```
