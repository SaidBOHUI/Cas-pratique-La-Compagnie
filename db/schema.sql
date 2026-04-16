-- ============================================================================
-- SCHEMA.SQL — Modélisation Postgres pour l'assistant opérationnel aérien
-- ============================================================================
-- Contexte : pipeline n8n → Postgres → LLM → Slack
-- Principes : idempotence (clés naturelles + ON CONFLICT), intégrité référentielle,
--             typage strict, et indexation ciblée pour les requêtes ops critiques.
-- ============================================================================

-- =========================
-- 1. TABLE : flights
-- =========================
-- Représente un vol unique identifié par son numéro de vol + date de départ.
-- On utilise un UUID interne comme PK technique pour découpler l'identité
-- métier (flight_number + scheduled_departure) de la clé de jointure.

CREATE TABLE IF NOT EXISTS flights (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Identité métier (couple unique = clé naturelle pour l'idempotence)
    flight_number       VARCHAR(10)   NOT NULL,  -- ex: 'AF1234'
    scheduled_departure TIMESTAMPTZ   NOT NULL,  -- date+heure prévue (UTC)

    origin              VARCHAR(4)    NOT NULL,  -- code IATA : 'CDG'
    destination         VARCHAR(4)    NOT NULL,  -- code IATA : 'JFK'
    status              VARCHAR(20)   NOT NULL DEFAULT 'scheduled',
                        -- scheduled | boarding | departed | arrived | cancelled
    actual_departure    TIMESTAMPTZ,             -- NULL si pas encore parti
    actual_arrival      TIMESTAMPTZ,

    -- Métadonnée pipeline
    created_at          TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ   NOT NULL DEFAULT NOW(),

    -- Contrainte d'unicité = fondement de l'UPSERT idempotent
    CONSTRAINT uq_flight_natural_key UNIQUE (flight_number, scheduled_departure)
);

-- =========================
-- 2. TABLE : incidents
-- =========================
-- Un incident est TOUJOURS rattaché à un vol (FK → flights).
-- severity : 1 (info) → 5 (critique, sécurité immédiate).

CREATE TABLE IF NOT EXISTS incidents (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    flight_id           UUID          NOT NULL
                        REFERENCES flights(id) ON DELETE CASCADE,

    -- Identité métier pour l'idempotence (un même incident ne doit pas
    -- être inséré deux fois si le pipeline rejoue)
    incident_ref        VARCHAR(30)   NOT NULL UNIQUE,  -- ex: 'INC-2025-04-00421'

    severity            SMALLINT      NOT NULL CHECK (severity BETWEEN 1 AND 5),
    category            VARCHAR(50),   -- 'mechanical', 'weather', 'pax', 'security'…
    description         TEXT          NOT NULL,
    occurred_at         TIMESTAMPTZ   NOT NULL DEFAULT NOW(),

    created_at          TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

-- =========================
-- 3. TABLE : ai_insights
-- =========================
-- Stocke le résultat structuré de l'analyse LLM pour chaque incident.
-- Relation 1-to-1 avec incidents (un insight par incident analysé).

CREATE TABLE IF NOT EXISTS ai_insights (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    incident_id           UUID        NOT NULL UNIQUE
                          REFERENCES incidents(id) ON DELETE CASCADE,

    normalized_category   VARCHAR(50)  NOT NULL,  -- catégorie normalisée par le LLM
    ops_summary           TEXT         NOT NULL,  -- résumé opérationnel (1-2 phrases)
    recommended_action    TEXT         NOT NULL,  -- action recommandée
    confidence_score      NUMERIC(3,2) NOT NULL CHECK (confidence_score BETWEEN 0 AND 1),

    model_used            VARCHAR(50)  NOT NULL DEFAULT 'claude-sonnet-4-20250514',
    prompt_version        VARCHAR(10)  NOT NULL DEFAULT 'v1',

    analyzed_at           TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);


-- ============================================================================
-- STRATÉGIE D'INDEXATION — Priorisée par impact réel sur les requêtes du sujet
-- ============================================================================
--
-- MÉTHODOLOGIE : on part des 2 requêtes demandées et on identifie le goulot
-- d'étranglement de chacune, au lieu d'inventer des use cases hypothétiques.
--
-- ============================================================================

-- ============================================================================
-- INDEX #1 (CRITIQUE) : Clé étrangère incidents.flight_id
-- ============================================================================
-- REQUÊTE SERVIE  : Requête 2 (incidents par route + sévérité moyenne)
--
-- POURQUOI C'EST LE PLUS IMPORTANT :
-- La Requête 2 fait un JOIN entre flights et incidents, puis agrège.
-- Sans cet index, Postgres doit scanner TOUTE la table incidents pour
-- résoudre la jointure.
--
-- À volume actuel (5K vols, 20K incidents) : ~200ms, acceptable.
-- À x100 (500K vols, 2M incidents) : sans index, le Hash Join doit
-- construire une hash table de 2M lignes en mémoire. Avec l'index,
-- Postgres peut utiliser un Merge Join ou un Index Nested Loop
-- efficace → le JOIN reste performant au lieu de saturer la RAM.
--
-- BONUS : cet index accélère aussi les DELETE CASCADE (quand on
-- supprime un vol, Postgres retrouve instantanément ses incidents)
-- et les lookups ponctuels ("affiche les incidents du vol AF1234").
-- ============================================================================

CREATE INDEX idx_incidents_flight_id ON incidents (flight_id);

-- ============================================================================
-- INDEX #2 (OPTIMISATION) : Index partiel sur les vols ayant décollé
-- ============================================================================
-- REQUÊTE SERVIE  : Requête 1 (vols avec retard > 30 min)
--
-- La Requête 1 filtre sur : actual_departure IS NOT NULL
--   AND actual_departure > scheduled_departure + INTERVAL '30 minutes'
--
-- HONNÊTETÉ SUR LE GAIN :
-- Dans une base historique, ~85-95% des vols ONT décollé. La clause
-- WHERE actual_departure IS NOT NULL n'exclut donc qu'une petite
-- fraction (vols futurs/annulés). Le gain en compacité est modeste.
--
-- L'intérêt réel de cet index est d'offrir à Postgres un Index Scan
-- trié sur actual_departure au lieu d'un Seq Scan + Sort, ce qui
-- accélère le ORDER BY delay_minutes DESC de la Requête 1.
-- À x100 en volume (500K vols), le tri en mémoire d'un Seq Scan
-- complet devient coûteux ; un index pré-trié l'évite.
--
-- L'idéal serait d'indexer directement le retard (actual - scheduled),
-- mais Postgres ne permet pas de comparer deux colonnes dans la clause
-- WHERE d'un index partiel. C'est donc le meilleur compromis possible.
-- ============================================================================

CREATE INDEX idx_flights_delayed
    ON flights (actual_departure)
    WHERE actual_departure IS NOT NULL;

-- ============================================================================
-- INDEX OPTIONNEL : Route (origin, destination)
-- ============================================================================
-- NOTE : Cet index N'accélère PAS la Requête 2 telle que formulée.
-- Un GROUP BY global (toutes les routes) préfère un Seq Scan + HashAggregate.
-- L'index ne serait utile que pour un filtre sur une route spécifique
-- (WHERE origin = 'CDG' AND destination = 'JFK'), ce qui est un besoin
-- probable en dashboard mais pas demandé ici. On le laisse commenté.
-- ============================================================================

-- CREATE INDEX idx_flights_route ON flights (origin, destination);

-- Index 1:1 pour accélérer les lookups ai_insights par incident
CREATE INDEX idx_ai_insights_incident_id ON ai_insights (incident_id);
