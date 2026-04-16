# Architecture — Ops Assistant

## Vue d'ensemble

```
┌─────────────┐     ┌──────────┐     ┌──────────┐     ┌───────────┐     ┌─────────┐
│  JSON Files │────▶│   n8n    │────▶│ Postgres │────▶│  FastAPI  │────▶│  Slack  │
│ (vols/inc.) │     │ workflow │     │ (upsert) │     │ + Claude  │     │ webhook │
└─────────────┘     └──────────┘     └──────────┘     └───────────┘     └─────────┘
     Trigger           Load &           Store          Analyze &          Alert
   (schedule/         parse            (idempotent)    classify
    webhook)
```

## Workflow n8n — 5 nodes

| # | Node | Type n8n | Rôle | Idempotence / Résilience |
|---|------|----------|------|--------------------------|
| 1 | **Trigger** | Schedule / Webhook | Déclenche le pipeline toutes les 15 min ou sur événement | Le schedule est naturellement idempotent (même données = même résultat) |
| 2 | **Load JSON** | Read Binary File / HTTP Request | Charge les fichiers JSON de vols et incidents | Lecture seule, pas d'effet de bord |
| 3 | **Upsert Postgres** | Postgres Node | INSERT ... ON CONFLICT DO UPDATE | Clés naturelles (flight_number+date, incident_ref) → pas de doublons |
| 4 | **Appel API IA** | HTTP Request | POST /ai/analyze pour chaque nouvel incident | L'API vérifie si l'insight existe déjà avant d'appeler le LLM |
| 5 | **Slack Alert** | Slack Node | Poste un message formaté avec le résumé IA | Retry x3 avec backoff. Si Slack down → log en DB (voir ci-dessous) |

## Garantie d'idempotence (Node 3 — Upsert)

L'insertion utilise `ON CONFLICT ... DO UPDATE` :

```sql
INSERT INTO flights (flight_number, scheduled_departure, origin, destination, status, actual_departure)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (flight_number, scheduled_departure)
DO UPDATE SET
    status = EXCLUDED.status,
    actual_departure = EXCLUDED.actual_departure,
    updated_at = NOW();
```

Si le pipeline rejoue (crash et restart, double trigger), les mêmes données produisent le même état final. Aucun doublon.

## Gestion de panne Slack (Node 5)

Stratégie en 3 niveaux :

1. **Retry automatique** : n8n retry x3 avec backoff exponentiel (1s, 4s, 16s).
2. **Dead letter** : si les 3 retries échouent, le message est écrit dans une table `failed_alerts` en Postgres (jamais de perte de données).
3. **Monitoring** : un second workflow n8n tourne toutes les 5 min et retente les alertes en `failed_alerts` qui ont moins de 3 tentatives.

Le pipeline principal ne bloque jamais sur une panne Slack — l'analyse IA est déjà persistée en DB.

## Sécurité API

L'endpoint `POST /ai/analyze` est protégé par un header `X-API-Key` vérifié côté serveur.

- n8n stocke la clé dans ses credentials (chiffrées).
- En prod (Coolify/Azure), la clé est dans les variables d'environnement, jamais dans le code.
- Pour un contexte entreprise, on évoluerait vers OAuth2 / JWT avec expiration.

## Gestion des secrets (Coolify / Azure)

| Secret | Où il vit | Rotation |
|--------|-----------|----------|
| `DATABASE_URL` | Coolify env vars / Azure Key Vault | À chaque rotation de mot de passe DB |
| `OPS_API_KEY` | Coolify env vars | Trimestrielle |
| `ANTHROPIC_API_KEY` | Coolify env vars / Azure Key Vault | Selon politique Anthropic |
| `SLACK_WEBHOOK_URL` | n8n credentials (chiffré) | À chaque changement de channel |

Lors d'un redéploiement Kubernetes/Coolify : les secrets sont injectés comme variables d'environnement au runtime, jamais buildés dans l'image Docker. Un rolling update remplace les pods un par un → zéro downtime.
