# CAS PRATIQUE — Développeur Workflow IA Junior

## Infrastructure de déploiement

Le projet est déployé sur une infrastructure auto-hébergée via **Coolify** (PaaS open-source) sur un serveur **Hetzner**. Tous les services tournent en interne :

| Service | URL / Accès | Hébergement |
|---------|-------------|-------------|
| Coolify | Dashboard interne | Hetzner (auto-hébergé) |
| n8n | `https://n8n.sbohui.fr` | Stack Docker dans Coolify |
| API FastAPI | `https://app.sbohui.fr` | Container Docker dans Coolify |
| Postgres | Réseau Docker interne | Service séparé dans Coolify |

### Credentials nécessaires pour tester

| Variable | Où la configurer | Usage |
|----------|-----------------|-------|
| `DATABASE_URL` | Coolify → API → Environment Variables | Connexion Postgres (format: `postgresql://user:pwd@host:port/ops_assistant`) |
| `OPENAI_API_KEY` | Coolify → API → Environment Variables | Appels GPT-4o pour l'analyse d'incidents |
| `OPS_API_KEY` | Coolify → API → Environment Variables + n8n (en dur dans le node HTTP Request) | Authentification de l'endpoint `/ai/analyze` |
| Credential Postgres (n8n) | n8n → Credentials → Postgres | Host: `sbohui.fr`, Port: `3000`, DB: `ops_assistant`, User/Pwd du service Postgres Coolify |
| Credential OpenAI (n8n) | n8n → Credentials → OpenAI | Clé API OpenAI (utilisé dans le workflow webhook alternatif avec AI Agent) |

> ⚠️ Aucun secret ne figure dans ce repo. Les credentials sont injectées via les variables d'environnement Coolify au runtime.

---

## Partie A — SQL & Data

### A1. Modélisation (3 tables)

```sql
CREATE TABLE IF NOT EXISTS flights (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    flight_id         VARCHAR(20)   NOT NULL UNIQUE,   -- 'LC123'
    route             VARCHAR(15)   NOT NULL,           -- 'ORY-EWR'
    sched_dep_utc     TIMESTAMPTZ   NOT NULL,
    actual_dep_utc    TIMESTAMPTZ,
    status            VARCHAR(20)   NOT NULL DEFAULT 'scheduled',
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS incidents (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_id       VARCHAR(20)   NOT NULL UNIQUE,    -- 'INC45'
    flight_id         UUID          NOT NULL
                      REFERENCES flights(id) ON DELETE CASCADE,
    description       TEXT          NOT NULL,
    severity          SMALLINT      NOT NULL CHECK (severity BETWEEN 1 AND 5),
    created_at_utc    TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ai_insights (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_id           UUID NOT NULL UNIQUE
                          REFERENCES incidents(id) ON DELETE CASCADE,
    normalized_category   VARCHAR(50)  NOT NULL,
    ops_summary           TEXT         NOT NULL,
    recommended_action    TEXT         NOT NULL,
    confidence_score      NUMERIC(3,2) NOT NULL CHECK (confidence_score BETWEEN 0 AND 1),
    model_used            VARCHAR(50)  NOT NULL DEFAULT 'gpt-4o',
    prompt_version        VARCHAR(10)  NOT NULL DEFAULT 'v1',
    analyzed_at           TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);
```

**Choix de conception :**

- **UUID** comme clé primaire technique : évite les collisions en contexte distribué (n8n qui ingère en parallèle).
- **Clés naturelles UNIQUE** (`flight_id`, `incident_id`) : fondement de l'idempotence via `ON CONFLICT DO NOTHING`.
- **ON DELETE CASCADE** : un incident sans vol n'a pas de sens opérationnel.
- **CHECK sur severity** : garantit des valeurs métier cohérentes (1 à 5).

### A2. Requêtes SQL

**Requête 1 — Vols avec retard > 30 minutes :**

```sql
SELECT
    f.flight_id, f.route, f.sched_dep_utc, f.actual_dep_utc,
    ROUND(EXTRACT(EPOCH FROM (f.actual_dep_utc - f.sched_dep_utc)) / 60)::INT AS delay_minutes
FROM flights f
WHERE f.actual_dep_utc IS NOT NULL
  AND f.actual_dep_utc > f.sched_dep_utc + INTERVAL '30 minutes'
ORDER BY delay_minutes DESC;
```

**Requête 2 — Incidents par route + sévérité moyenne :**

```sql
SELECT
    f.route,
    COUNT(i.id)               AS incident_count,
    ROUND(AVG(i.severity), 1) AS avg_severity
FROM flights f
INNER JOIN incidents i ON i.flight_id = f.id
GROUP BY f.route
ORDER BY incident_count DESC, avg_severity DESC;
```

### Stratégie d'indexation

```sql
CREATE INDEX idx_incidents_flight_id ON incidents (flight_id);
CREATE INDEX idx_flights_departed ON flights (actual_dep_utc) WHERE actual_dep_utc IS NOT NULL;
CREATE INDEX idx_ai_insights_incident_id ON ai_insights (incident_id);
```

**Pourquoi ces index ?**

L'index #1 sur `incidents(flight_id)` est le choix le plus critique. La Requête 2 fait un `JOIN flights ↔ incidents` puis agrège par route. Sans cet index, Postgres doit scanner l'intégralité de la table incidents pour résoudre la jointure. Il accélère aussi les `DELETE CASCADE` et les lookups ponctuels.

L'index #2 est un index partiel sur `actual_dep_utc` pour les vols ayant décollé. Il accélère le tri de la Requête 1 via un Index Scan au lieu d'un Seq Scan + Sort.

> **Note d'honnêteté** : dans une base historique, ~85-95% des vols ont décollé, donc le filtre partiel n'exclut qu'une petite fraction. Le gain en compacité est modeste — l'intérêt réel est le tri pré-calculé.

**Que se passe-t-il à x100 en volume ?**

À 500K vols et 2M incidents, sans index #1, le Hash Join pour la Requête 2 doit construire une hash table de 2M lignes en mémoire → temps de réponse en secondes. Avec l'index, Postgres peut utiliser un Index Nested Loop efficace → le JOIN reste performant.

---

## Partie B — API

### Documentation interactive

La documentation Swagger est générée automatiquement par FastAPI et accessible à :
- **Swagger UI** : `https://app.sbohui.fr/docs`
- **ReDoc** : `https://app.sbohui.fr/redoc`

### Endpoints

**GET /ops/summary?date=YYYY-MM-DD** *(public)*

Retourne les vols retardés et incidents par route. Le paramètre `date` est optionnel — sans date, toutes les données sont retournées.

```json
{
  "date": "2026-01-10",
  "generated_at": "2026-04-17T01:56:13.238050",
  "delayed_flights": [
    {
      "flight_id": "LC123",
      "route": "ORY-EWR",
      "sched_dep_utc": "2026-01-10T10:00:00+00:00",
      "actual_dep_utc": "2026-01-10T10:42:00+00:00",
      "delay_minutes": 42
    }
  ],
  "incidents_by_route": [
    { "route": "ORY-EWR", "incident_count": 2, "avg_severity": 3.5 }
  ]
}
```

**POST /ai/analyze?flight_id=LC123** *(protégé par API key)*

Analyse tous les incidents d'un vol via GPT-4o. Persiste automatiquement les résultats dans `ai_insights`. Idempotent : si un incident a déjà été analysé, retourne le résultat existant sans rappeler le LLM.

```json
{
  "flight_id": "LC123",
  "insights": [
    {
      "incident_id": "INC45",
      "description": "Late baggage delivery, passenger unhappy",
      "insight": {
        "normalized_category": "ground_ops",
        "ops_summary": "Retard de livraison bagages causant l'insatisfaction d'un passager.",
        "recommended_action": "Escalader au superviseur handling. Vérifier conformité SLA bagages.",
        "confidence_score": 0.87
      }
    }
  ],
  "model_used": "gpt-4o",
  "analyzed_at": "2026-04-17T02:00:00Z"
}
```

**Validation des entrées :**
- `date` : regex `^\d{4}-\d{2}-\d{2}$` + vérification de validité
- `flight_id` : vérification d'existence en base avant traitement (404 si absent)
- `description` : minimum 10 caractères pour éviter les appels LLM inutiles

**Gestion d'erreurs :** 400 (paramètres invalides), 401 (API key manquante), 404 (ressource non trouvée), 503 (DB ou LLM indisponible → fallback règles métier)

### Comment empêcher un utilisateur non autorisé de déclencher l'analyse IA ?

Protection par **API Key** via le header `X-API-Key`. L'API vérifie ce header avant tout traitement sur `/ai/analyze`. La clé est stockée dans les variables d'environnement Coolify (jamais dans le code). L'endpoint `/ops/summary` reste public car il est en lecture seule, sans coût externe.

**Évolution possible** : OAuth2/JWT avec expiration, scopes (`read:ops`, `write:analyze`), et rate limiting.

---

## Partie C — Workflow n8n

### Architecture : 4 workflows

**Pipeline Ops — Analyse IA** *(workflow principal)*

```
Formulaire (flight_id) → POST /ai/analyze?flight_id=... → Slack Alert
```

| Node | Type | Rôle |
|------|------|------|
| Formulaire | Form Trigger | L'utilisateur saisit un `flight_id` |
| Appel API IA | HTTP Request (POST) | Appelle l'API avec header `X-API-Key` |
| Slack Alert | Slack | Message formaté avec catégorie, résumé, action, confiance |

**Pipeline Ops — Summary Dashboard**

```
Formulaire Date (datePicker) → GET /ops/summary?date=... → Slack Rapport
```

| Node | Type | Rôle |
|------|------|------|
| Formulaire Date | Form Trigger | L'utilisateur saisit une date |
| Appel API Summary | HTTP Request (GET) | Récupère le résumé opérationnel |
| Slack Rapport | Slack | Rapport formaté : vols retardés + incidents par route |

**Incident form simulation (bonus webhook)** *(simule une plateforme externe)*

```
Formulaire Incident → POST webhook /ops-ingest (vers le workflow webhook)
```

Simule la soumission d'un incident depuis une plateforme externe. Les champs `incident_id` et `created_at_utc` sont auto-générés.

**Incident creation (bonus Webhook)** *(traitement temps réel)*

```
Webhook /ops-ingest → Upsert Postgres → POST /ai/analyze → Slack Alert
```

Reçoit un incident en push, l'insère en base avec requête paramétrée (protection injection SQL), puis appelle l'API IA pour analyse et notification.

### Comment garantir l'idempotence ?

**Côté n8n (Upsert Postgres)** : la requête utilise `ON CONFLICT (incident_id) DO NOTHING` avec des paramètres bindés ($1, $2...) via `queryReplacement`. Si le pipeline rejoue, pas de doublon.

```sql
INSERT INTO incidents (incident_id, flight_id, severity, description, created_at_utc)
SELECT $1, f.id, $3, $4, $5::timestamptz
FROM flights f WHERE f.flight_id = $2
ON CONFLICT (incident_id) DO NOTHING
RETURNING *;
```

**Côté API** : `POST /ai/analyze` vérifie si un insight existe déjà avant d'appeler GPT. Si oui, il retourne le résultat existant.

**Protection injection SQL** : les valeurs ne sont jamais interpolées dans le SQL. Elles passent par les query parameters natifs de Postgres (`$1`, `$2`...), qui échappent automatiquement les caractères spéciaux (apostrophes, guillemets).

### Que se passe-t-il si Slack est indisponible ?

Le node Slack est configuré avec `continueOnFail: true` et `retryOnFail: true` (3 tentatives, 5s entre chaque). Le pipeline ne bloque jamais — l'analyse IA est déjà persistée en base via l'API. Les exécutions en erreur sont visibles dans l'historique n8n.

### Où sont stockés les secrets n8n ?

Les credentials (Postgres, OpenAI, Slack) sont **chiffrées** dans la base interne de n8n. L'export JSON ne contient qu'une référence (ID + nom), jamais les secrets. L'API key est configurée en dur dans le node HTTP Request (les variables d'environnement n8n nécessitent une configuration Enterprise).

---

## Partie D — IA

### D1. Prompt système

```
You are an aviation operations analyst. Given an incident description, extract
structured information as JSON.

RESPOND WITH ONLY valid JSON, no markdown, no explanation. Schema:
{
  "normalized_category": one of ["mechanical","weather","pax_medical",
    "pax_behavior","security","bird_strike","ground_ops","atc","cargo","other"],
  "ops_summary": "1-2 sentence factual summary for an ops briefing",
  "recommended_action": "specific next step for the ops team",
  "confidence_score": float between 0.0 and 1.0
}

RULES:
- If the description is ambiguous, set confidence_score below 0.6
- If the description is too short or incoherent, return category "other"
  with confidence_score 0.1
- Never invent facts not present in the description
- ops_summary must be in the same language as the input description
```

### Validation / Fallback

1. **Validation JSON** : si le LLM ne retourne pas du JSON valide → fallback règles métier
2. **Validation Pydantic** : si `normalized_category` hors enum ou `confidence_score` hors [0,1] → fallback
3. **Timeout 30s** : si le LLM ne répond pas → fallback

**Fallback par règles métier** (keyword matching) :

```python
rules = [
    (["hydraulic", "engine", "gear", "flap", "pressur"], "mechanical"),
    (["turbulence", "wind", "storm", "ice", "weather"],  "weather"),
    (["medical", "allerg", "faint", "sick", "vomi"],     "pax_medical"),
    (["unruly", "intoxicat", "fight", "refus"],          "pax_behavior"),
    (["security", "unattended", "threat", "bomb"],       "security"),
    (["bird", "strike", "ingestion"],                    "bird_strike"),
    (["baggage", "bag", "gate", "ramp", "ground"],       "ground_ops"),
]
```

Le fallback retourne `confidence_score: 0.3` et le tag `[FALLBACK]`.

### Exemple d'incident piège

> "ok so basically the thing happened again, you know, like last time with the stuff on the left side, John said it was fine but idk lol"

**Pourquoi c'est piège** : aucun terme technique, référence à un événement inconnu, langage informel. Le LLM pourrait halluciner une catégorie.

**Protection** : le prompt impose `confidence_score` < 0.6 si ambigu et 0.1 si incohérent. Le pipeline filtre les résultats à faible confiance pour revue humaine.

### D2. Choix : Option B — Règles métiers + fallback LLM

| Critère | Règles + LLM | Modèle DL custom |
|---------|-------------|------------------|
| Données d'entraînement | Aucune | Milliers d'incidents labellisés |
| Temps de mise en prod | Heures | Semaines/mois |
| Explicabilité | Totale | Boîte noire |
| Coût | ~0.003$/incident | GPU, MLOps, monitoring drift |
| Résilience | Fallback si LLM down | Pas de fallback naturel |
| Auditabilité | Chaque décision traçable | Difficile à auditer |

**Pourquoi plus pertinent qu'un deep learning complexe ?**

Dans un contexte aéronautique, l'explicabilité et l'auditabilité sont des exigences réglementaires (EASA, FAA). Un système traçable (prompt versionné + score de confiance + fallback déterministe) est plus défendable qu'un réseau de neurones opaque. Pour un prototype, les règles + LLM se déploient en heures sans données d'entraînement.

---

## Partie E — Docker & Azure

### Dockerfile commenté

```dockerfile
# Multi-stage build pour une image légère (~60MB)
FROM python:3.12-slim AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
RUN useradd --create-home appuser
WORKDIR /app
COPY --from=builder /install /usr/local
COPY . .
EXPOSE 8000
USER appuser

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
```

### Déploiement actuel (Coolify) vs Azure

| | Coolify (actuel) | Azure (cible) |
|---|---|---|
| Postgres | Service Docker dans Coolify | Azure Database for PostgreSQL |
| API | Container déployé depuis GitHub | Azure Container Apps |
| n8n | Stack Docker (n8n + Postgres interne) | Azure Container Apps ou VM |
| Secrets | Variables d'env Coolify | Azure Key Vault |
| Proxy | Traefik (intégré Coolify) | Azure Application Gateway |

**Kubernetes (conceptuel)** : chaque service tourne dans un pod séparé. Un Deployment avec 2+ replicas pour l'API garantit la haute disponibilité. Les secrets sont injectés via Kubernetes Secrets, jamais buildés dans l'image Docker.

### Où stockez-vous les secrets ?

| Secret | Coolify | Azure |
|--------|---------|-------|
| `DATABASE_URL` | Environment Variables du service | Key Vault |
| `OPENAI_API_KEY` | Environment Variables du service | Key Vault |
| `OPS_API_KEY` | Environment Variables + n8n node | Key Vault |
| Credentials n8n | Chiffrées dans la base interne n8n | Idem |

### Que se passe-t-il lors d'un redéploiement ?

Coolify effectue un **rolling update** : le nouveau container démarre, le health check (`/health`) vérifie la connectivité DB, puis le proxy redirige le trafic. L'ancien container est arrêté. Les secrets sont relus depuis les variables d'environnement au démarrage — pas besoin de rebuild si seul un secret change. Résultat : **zéro downtime**.