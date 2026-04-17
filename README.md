# CAS PRATIQUE — Développeur Workflow IA Junior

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

- **UUID** comme clé primaire technique : évite les collisions en contexte distribué (n8n qui ingère en parallèle). Le coût en stockage est marginal.
- **Clés naturelles UNIQUE** (`flight_id`, `incident_id`) : fondement de l'idempotence. Permet `INSERT ... ON CONFLICT DO NOTHING` — si le pipeline rejoue, pas de doublons.
- **ON DELETE CASCADE** : un incident sans vol n'a pas de sens opérationnel. Même logique pour ai_insights → incidents.
- **CHECK sur severity** : garantit des valeurs métier cohérentes (1 à 5).

### A2. Requêtes SQL

**Requête 1 — Vols avec retard > 30 minutes :**

```sql
SELECT
    f.flight_id,
    f.route,
    f.sched_dep_utc,
    f.actual_dep_utc,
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
-- INDEX #1 (CRITIQUE) : clé étrangère incidents.flight_id
CREATE INDEX idx_incidents_flight_id ON incidents (flight_id);

-- INDEX #2 (OPTIMISATION) : index partiel vols ayant décollé
CREATE INDEX idx_flights_departed
    ON flights (actual_dep_utc)
    WHERE actual_dep_utc IS NOT NULL;

-- INDEX #3 : relation 1:1 ai_insights ↔ incidents
CREATE INDEX idx_ai_insights_incident_id ON ai_insights (incident_id);
```

**Pourquoi ces index ?**

L'index #1 sur `incidents(flight_id)` est le choix le plus critique. La Requête 2 fait un `JOIN flights ↔ incidents` puis agrège par route. Sans cet index, Postgres doit scanner l'intégralité de la table `incidents` pour résoudre la jointure. Il accélère aussi les `DELETE CASCADE` et les lookups ponctuels ("quels incidents pour ce vol ?").

L'index #2 est un index partiel sur `actual_dep_utc` pour les vols ayant effectivement décollé. Il accélère le tri (`ORDER BY delay_minutes DESC`) de la Requête 1 via un Index Scan au lieu d'un Seq Scan + Sort.

> **Note** : dans une base historique, ~85-95% des vols ont décollé, donc le filtre `WHERE actual_dep_utc IS NOT NULL` n'exclut qu'une petite fraction. Le gain en compacité est modeste. L'intérêt réel est le tri pré-calculé.

**Que se passe-t-il à x100 en volume ?**

À 500K vols et 2M incidents :
- **Sans index #1** : le Hash Join pour la Requête 2 doit construire une hash table de 2M lignes en mémoire → temps de réponse en secondes, saturation RAM possible. **Avec l'index** : Postgres peut utiliser un Index Nested Loop efficace → le JOIN reste performant.
- **Sans index #2** : la Requête 1 fait un Seq Scan de 500K lignes + Sort en mémoire. **Avec l'index** : Index Scan pré-trié → résultat quasi-instantané.

---

## Partie B — API

### Endpoints

**GET /ops/summary?date=YYYY-MM-DD**

Retourne les vols retardés et incidents par route pour une date donnée.

```json
// Réponse 200 OK
{
  "date": "2026-01-10",
  "delayed_flights": [
    {
      "flight_id": "LC123",
      "route": "ORY-EWR",
      "sched_dep_utc": "2026-01-10T10:00:00Z",
      "actual_dep_utc": "2026-01-10T10:42:00Z",
      "delay_minutes": 42
    }
  ],
  "incidents_by_route": [
    {
      "route": "ORY-EWR",
      "incident_count": 2,
      "avg_severity": 3.5
    }
  ]
}

// Réponse 400 Bad Request (date invalide)
{ "error": "Invalid date format. Expected YYYY-MM-DD." }
```

**POST /ai/analyze?flight_id=LC123**

Déclenche l'analyse LLM des incidents liés au vol spécifié.

```json
// Requête
POST /ai/analyze?flight_id=LC123

// Réponse 200 OK
{
  "flight_id": "LC123",
  "insights": [
    {
      "incident_id": "INC45",
      "normalized_category": "ground_ops",
      "ops_summary": "Late baggage delivery causing passenger dissatisfaction on ORY-EWR flight.",
      "recommended_action": "Escalate to ground handling supervisor. Review baggage SLA compliance.",
      "confidence_score": 0.87
    }
  ],
  "model_used": "gpt-4o",
  "analyzed_at": "2026-01-10T12:00:00Z"
}

// Réponse 404
{ "error": "Flight LC999 not found." }

// Réponse 401
{ "error": "Invalid or missing API key." }
```

**Validation des entrées :**
- `date` : regex `^\d{4}-\d{2}-\d{2}$` + vérification de validité
- `flight_id` : vérification d'existence en base avant traitement
- `description` : minimum 10 caractères pour éviter les appels LLM inutiles

**Gestion d'erreurs :**
- 400 : paramètres invalides
- 401 : API key manquante ou invalide
- 404 : ressource non trouvée
- 503 : base de données ou LLM indisponible → fallback règles métier

### Comment empêcher un utilisateur non autorisé de déclencher l'analyse IA ?

Protection par **API Key** dans un header HTTP :

```
X-API-Key: ops-secret-key-2025
```

L'API vérifie ce header avant tout traitement sur `/ai/analyze`. La clé est stockée dans les variables d'environnement (jamais dans le code). Dans n8n, elle est configurée dans les credentials (chiffrées).

**Évolution possible** : pour un contexte entreprise, on migrerait vers OAuth2/JWT avec expiration, scopes de permission (`read:ops`, `write:analyze`), et rate limiting par utilisateur.

---

## Partie C — Workflow n8n

### Architecture : 3 workflows

**WF1 — Rapport Matinal Ops** (Schedule → Postgres → Slack)

| Node | Type | Rôle |
|------|------|------|
| Morning Schedule | Schedule Trigger | Cron `0 7 * * 1-5` (lun-ven 7h) |
| Fetch Yesterday Insights | Postgres | Requête : incidents analysés dans les dernières 24h |
| Slack Morning Report | Slack | Message formaté avec récap des incidents |

**WF2 — Formulaire Incident (Simulateur)** (Form → HTTP Request)

| Node | Type | Rôle |
|------|------|------|
| Formulaire Incident | Form Trigger | Formulaire web : flight_id, sévérité (dropdown 1-5), description, date incident |
| Envoyer au Pipeline | HTTP Request | POST vers le webhook du WF3 avec `incident_id` auto-généré |

*Ce workflow simule une plateforme externe de signalement d'incidents.*

**WF3 — Pipeline Incident** (Webhook → Postgres → IA → Slack)

| Node | Type | Rôle |
|------|------|------|
| Webhook Trigger | Webhook | Reçoit le JSON incident en POST `/ops-ingest` |
| Upsert Postgres | Postgres | INSERT avec requête paramétrée ($1, $2...) et ON CONFLICT |
| Analyse IA | Information Extractor | Extrait normalized_category, ops_summary, recommended_action, confidence_score |
| OpenAI Chat Model | LLM sub-node | GPT-4o connecté à l'Information Extractor |
| Slack Alert | Slack | Alerte temps réel formatée |

### Comment garantir l'idempotence ?

L'insertion utilise `ON CONFLICT (incident_id) DO NOTHING` :

```sql
INSERT INTO incidents (incident_id, flight_id, severity, description, created_at_utc)
SELECT $1, f.id, $3, $4, $5::timestamptz
FROM flights f
WHERE f.flight_id = $2
ON CONFLICT (incident_id) DO NOTHING
RETURNING id::text, description;
```

Si le pipeline rejoue (crash, double trigger, retry automatique), le même `incident_id` ne produit pas de doublon. Les requêtes utilisent des **paramètres bindés** ($1, $2...) via l'option `queryReplacement` du node Postgres n8n, ce qui protège aussi contre les **injections SQL**.

### Que se passe-t-il si Slack est indisponible ?

Stratégie en 3 niveaux :

1. **Retry automatique** : le node Slack est configuré avec `retryOnFail: true`, `maxTries: 3`, `waitBetweenTries: 5000ms` (backoff).
2. **Continue on fail** : `continueOnFail: true` — le pipeline ne bloque jamais sur une panne Slack. L'analyse IA est déjà persistée en base.
3. **Monitoring** : les exécutions en erreur sont visibles dans l'historique n8n. Un workflow de monitoring peut retenter les alertes échouées.

Le principe : **ne jamais perdre l'analyse** même si la notification échoue.

### Où sont stockés les secrets n8n ?

Les credentials (Postgres, OpenAI, Slack) sont stockées **chiffrées** dans la base interne de n8n. Elles ne sont jamais exportées en clair dans le JSON du workflow — l'export contient uniquement une référence (ID + nom).

Pour les variables d'environnement (API keys, URLs), elles sont configurées dans Coolify/Azure et injectées au runtime, jamais committées dans le code.

---

## Partie D — IA

### D1. Prompt système

```
You are an aviation operations analyst. You extract structured incident data
from descriptions.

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

**Choix de conception du prompt :**
- **Enum fermé** de catégories : empêche le LLM d'inventer des catégories, facilite l'agrégation dashboard.
- **confidence_score auto-évalué** : permet de router les cas < 0.6 vers une revue humaine.
- **JSON strict** : pas de markdown, pas d'explication — parsing fiable.

### Format JSON attendu

```json
{
  "normalized_category": "ground_ops",
  "ops_summary": "Late baggage delivery causing passenger dissatisfaction.",
  "recommended_action": "Escalate to ground handling supervisor. Review baggage SLA.",
  "confidence_score": 0.87
}
```

### Validation / Fallback

1. **Validation JSON** : si le LLM ne retourne pas du JSON valide → fallback règles métier.
2. **Validation schéma** : si `normalized_category` n'est pas dans l'enum, ou `confidence_score` hors [0,1] → fallback.
3. **Timeout** : si le LLM ne répond pas en 30s → fallback.

**Fallback par règles métier** (keyword matching) :

```python
rules = [
    (["hydraulic", "engine", "gear", "flap", "pressur"], "mechanical"),
    (["turbulence", "wind", "storm", "ice", "weather"],  "weather"),
    (["medical", "allerg", "faint", "sick"],              "pax_medical"),
    (["unruly", "intoxicat", "fight", "refus"],           "pax_behavior"),
    (["security", "unattended", "threat", "bomb"],        "security"),
    (["bird", "strike", "ingestion"],                     "bird_strike"),
    (["baggage", "gate", "ramp", "ground", "delay"],      "ground_ops"),
]
```

Le fallback retourne toujours `confidence_score: 0.3` et le tag `[FALLBACK]` dans le summary.

### Exemple d'incident piège

> "ok so basically the thing happened again, you know, like last time with the stuff on the left side, John said it was fine but idk lol"

**Pourquoi c'est piège :**
- Aucun terme technique aéro → le LLM pourrait halluciner une catégorie
- Référence à un événement passé non fourni ("like last time")
- Langage informel, ambiguïté totale

**Ce que le système devrait retourner :**
```json
{
  "normalized_category": "other",
  "ops_summary": "Vague report referencing a recurring issue. No technical detail.",
  "recommended_action": "Request clarification from reporting party.",
  "confidence_score": 0.2
}
```

**Protection** : le prompt impose `confidence_score` < 0.6 si ambiguïté et 0.1 si incohérent. Le pipeline peut filtrer les résultats à faible confiance pour revue humaine.

### D2. Choix : Option B — Règles métiers + fallback LLM

**Justification :**

| Critère | Règles + LLM | Modèle DL custom |
|---------|-------------|------------------|
| Données d'entraînement | Aucune nécessaire | Milliers d'incidents labellisés |
| Temps de mise en prod | Heures | Semaines/mois |
| Explicabilité | Totale (prompt + règles visibles) | Boîte noire |
| Maintenance | Modifier le prompt ou une règle | Re-entraîner le modèle |
| Coût | ~0.003$/incident (API GPT) | GPU, MLOps, monitoring de drift |
| Résilience | Fallback si LLM down | Pas de fallback naturel |
| Auditabilité | Chaque décision traçable | Difficile à auditer |

**Pourquoi c'est plus pertinent qu'un modèle deep learning complexe ?**

Dans un contexte aéronautique, l'explicabilité et l'auditabilité sont des exigences réglementaires (EASA, FAA). Un système dont chaque décision est traçable (prompt versionné + score de confiance + fallback déterministe) est infiniment plus défendable qu'un réseau de neurones opaque.

De plus, pour un prototype, les règles métier + LLM se mettent en production en quelques heures sans données d'entraînement. Un modèle ML custom nécessiterait des semaines de collecte, labellisation, entraînement et validation — disproportionné pour la phase actuelle.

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
# Sécurité : pas de root en runtime
RUN useradd --create-home appuser
WORKDIR /app
COPY --from=builder /install /usr/local
COPY . .
EXPOSE 8000
USER appuser

# Health check pour Coolify/Kubernetes
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# uvicorn en mode production
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
```

### Déploiement Azure

| Service | Solution Azure | Rôle |
|---------|---------------|------|
| Postgres | Azure Database for PostgreSQL | Managed, backups automatiques, scaling |
| API FastAPI | Azure Container Apps | Serverless containers, auto-scaling |
| n8n | Azure Container Apps (ou VM) | Orchestration workflows |
| Secrets | Azure Key Vault | Stockage chiffré des secrets |

**Kubernetes (conceptuel)** : chaque service tourne dans un pod séparé. Un Deployment avec 2+ replicas pour l'API garantit la haute disponibilité. Les secrets sont injectés via des Kubernetes Secrets référencés comme variables d'environnement, jamais buildés dans l'image Docker.

### Où stockez-vous les secrets ?

| Secret | Stockage | Rotation |
|--------|----------|----------|
| `DATABASE_URL` | Azure Key Vault / Coolify env vars | À chaque rotation mot de passe DB |
| `OPENAI_API_KEY` | Azure Key Vault / Coolify env vars | Selon politique OpenAI |
| `OPS_API_KEY` | Azure Key Vault / Coolify env vars | Trimestrielle |
| `SLACK_WEBHOOK_URL` | n8n credentials (chiffré) | À chaque changement de channel |

**Principe** : les secrets sont injectés comme variables d'environnement au runtime, jamais committés dans le code ni buildés dans l'image Docker. Le `.env.example` documente les variables attendues sans valeurs.

### Que se passe-t-il lors d'un redéploiement ?

Avec Azure Container Apps ou Kubernetes, un **rolling update** remplace les pods un par un :
1. Un nouveau pod démarre avec la nouvelle image
2. Le health check (`/health`) vérifie que le pod est prêt
3. Le traffic est routé vers le nouveau pod
4. L'ancien pod est arrêté

Résultat : **zéro downtime**. Les secrets sont re-lus depuis Key Vault au démarrage du nouveau pod — pas besoin de rebuild si seul un secret change.