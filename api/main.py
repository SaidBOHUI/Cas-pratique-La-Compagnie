"""
API Ops Assistant — FastAPI
Endpoints:
  GET  /ops/summary   → Dashboard opérationnel (vols retardés + incidents par route)
  POST /ai/analyze    → Analyse LLM d'un incident → JSON structuré
  GET  /health        → Health check pour Coolify/Kubernetes
"""

import os
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional
from uuid import UUID

import httpx
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Security, Depends
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

load_dotenv()

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://ops:ops@localhost:5432/ops_assistant")
API_KEY = os.getenv("OPS_API_KEY", "dev-key-change-me")
LLM_API_URL = os.getenv("LLM_API_URL", "https://api.anthropic.com/v1/messages")
LLM_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-4-20250514")
PROMPT_VERSION = "v1"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Database helper
# ---------------------------------------------------------------------------
def get_conn():
    """Return a psycopg2 connection. In production, use a connection pool."""
    return psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)


# ---------------------------------------------------------------------------
# Auth — simple API key header
# ---------------------------------------------------------------------------
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

async def verify_api_key(key: Optional[str] = Security(api_key_header)):
    if key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    return key


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------
class AnalyzeRequest(BaseModel):
    incident_id: UUID
    description: str = Field(..., min_length=10)

class AiInsight(BaseModel):
    normalized_category: str
    ops_summary: str
    recommended_action: str
    confidence_score: float = Field(ge=0, le=1)

class AnalyzeResponse(BaseModel):
    incident_id: UUID
    insight: AiInsight
    model_used: str
    prompt_version: str
    analyzed_at: str


# ---------------------------------------------------------------------------
# LLM System Prompt
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """You are an aviation operations analyst. Given an incident description, extract structured information as JSON.

RESPOND WITH ONLY valid JSON, no markdown, no explanation. Schema:
{
  "normalized_category": one of ["mechanical","weather","pax_medical","pax_behavior","security","bird_strike","ground_ops","atc","cargo","other"],
  "ops_summary": "1-2 sentence factual summary for an ops briefing",
  "recommended_action": "specific next step for the ops team",
  "confidence_score": float between 0.0 and 1.0
}

RULES:
- If the description is ambiguous, set confidence_score below 0.6
- If the description is too short or incoherent, return category "other" with confidence_score 0.1
- Never invent facts not present in the description
- ops_summary must be in the same language as the input description
"""


# ---------------------------------------------------------------------------
# LLM call with fallback
# ---------------------------------------------------------------------------
async def call_llm(description: str) -> AiInsight:
    """Call Claude API and parse structured response. Fallback on failure."""
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                LLM_API_URL,
                headers={
                    "x-api-key": LLM_API_KEY,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": LLM_MODEL,
                    "max_tokens": 500,
                    "system": SYSTEM_PROMPT,
                    "messages": [{"role": "user", "content": description}],
                },
            )
            resp.raise_for_status()
            data = resp.json()

            # Extract text from Claude response
            text = data["content"][0]["text"].strip()
            # Nettoyage: parfois le LLM enveloppe dans ```json ... ```
            if text.startswith("```"):
                text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

            parsed = json.loads(text)
            return AiInsight(**parsed)

    except (httpx.HTTPError, json.JSONDecodeError, KeyError, Exception) as e:
        logger.warning(f"LLM call failed ({type(e).__name__}: {e}), using fallback")
        return fallback_classify(description)


def fallback_classify(description: str) -> AiInsight:
    """Rule-based fallback when LLM is unavailable or returns garbage."""
    desc_lower = description.lower()

    # Simple keyword matching
    rules = [
        (["hydraulic", "engine", "gear", "flap", "pressur", "maintenance"], "mechanical"),
        (["turbulence", "wind", "storm", "ice", "lightning", "weather", "fog"], "weather"),
        (["medical", "allerg", "faint", "sick", "oxygen", "health"], "pax_medical"),
        (["unruly", "intoxicat", "fight", "refus", "disrupt"], "pax_behavior"),
        (["security", "unattended", "threat", "bomb", "suspicious"], "security"),
        (["bird", "strike", "ingestion"], "bird_strike"),
    ]

    category = "other"
    for keywords, cat in rules:
        if any(kw in desc_lower for kw in keywords):
            category = cat
            break

    return AiInsight(
        normalized_category=category,
        ops_summary=f"[FALLBACK] Incident auto-classified as {category}. Manual review required.",
        recommended_action="Escalate to duty manager for manual assessment — LLM analysis unavailable.",
        confidence_score=0.3,
    )


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("OPS Assistant API starting up")
    # Quick DB connectivity check
    try:
        conn = get_conn()
        conn.close()
        logger.info("Database connection OK")
    except Exception as e:
        logger.error(f"Database connection failed: {e}")
    yield
    logger.info("OPS Assistant API shutting down")

app = FastAPI(
    title="Ops Assistant API",
    version="0.1.0",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    """Health check for Coolify / load balancer."""
    try:
        conn = get_conn()
        conn.close()
        return {"status": "healthy", "db": "connected"}
    except Exception:
        raise HTTPException(503, detail="Database unavailable")


@app.get("/ops/summary")
async def ops_summary():
    """
    Dashboard opérationnel :
    - delayed_flights : vols avec retard > 30 min
    - incidents_by_route : nb incidents + sévérité moyenne par route
    """
    conn = get_conn()
    try:
        cur = conn.cursor()

        # Requête 1 — Vols retardés > 30 min
        cur.execute("""
            SELECT flight_number, origin, destination,
                   scheduled_departure, actual_departure,
                   ROUND(EXTRACT(EPOCH FROM (actual_departure - scheduled_departure)) / 60)::INT AS delay_minutes
            FROM flights
            WHERE actual_departure IS NOT NULL
              AND actual_departure > scheduled_departure + INTERVAL '30 minutes'
            ORDER BY delay_minutes DESC
        """)
        delayed = cur.fetchall()

        # Requête 2 — Incidents par route
        cur.execute("""
            SELECT f.origin, f.destination,
                   COUNT(i.id) AS incident_count,
                   ROUND(AVG(i.severity), 1) AS avg_severity
            FROM flights f
            INNER JOIN incidents i ON i.flight_id = f.id
            GROUP BY f.origin, f.destination
            ORDER BY incident_count DESC, avg_severity DESC
        """)
        by_route = cur.fetchall()

        return {
            "generated_at": datetime.utcnow().isoformat(),
            "delayed_flights": delayed,
            "incidents_by_route": by_route,
        }
    finally:
        conn.close()


@app.post("/ai/analyze", response_model=AnalyzeResponse)
async def analyze_incident(req: AnalyzeRequest, _key: str = Depends(verify_api_key)):
    """
    Analyse un incident via LLM et persiste le résultat.
    Protégé par API key (header X-API-Key).
    Idempotent : si l'incident a déjà un insight, on le retourne.
    """
    conn = get_conn()
    try:
        cur = conn.cursor()

        # Vérifier que l'incident existe
        cur.execute("SELECT id FROM incidents WHERE id = %s", (str(req.incident_id),))
        if not cur.fetchone():
            raise HTTPException(404, detail=f"Incident {req.incident_id} not found")

        # Idempotence : vérifier si déjà analysé
        cur.execute("SELECT * FROM ai_insights WHERE incident_id = %s", (str(req.incident_id),))
        existing = cur.fetchone()
        if existing:
            return AnalyzeResponse(
                incident_id=req.incident_id,
                insight=AiInsight(
                    normalized_category=existing["normalized_category"],
                    ops_summary=existing["ops_summary"],
                    recommended_action=existing["recommended_action"],
                    confidence_score=float(existing["confidence_score"]),
                ),
                model_used=existing["model_used"],
                prompt_version=existing["prompt_version"],
                analyzed_at=existing["analyzed_at"].isoformat(),
            )

        # Appel LLM
        insight = await call_llm(req.description)

        # Persistance
        cur.execute("""
            INSERT INTO ai_insights (incident_id, normalized_category, ops_summary,
                                     recommended_action, confidence_score, model_used, prompt_version)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (incident_id) DO UPDATE SET
                normalized_category = EXCLUDED.normalized_category,
                ops_summary = EXCLUDED.ops_summary,
                recommended_action = EXCLUDED.recommended_action,
                confidence_score = EXCLUDED.confidence_score,
                analyzed_at = NOW()
            RETURNING analyzed_at
        """, (
            str(req.incident_id), insight.normalized_category, insight.ops_summary,
            insight.recommended_action, insight.confidence_score, LLM_MODEL, PROMPT_VERSION,
        ))
        row = cur.fetchone()
        conn.commit()

        return AnalyzeResponse(
            incident_id=req.incident_id,
            insight=insight,
            model_used=LLM_MODEL,
            prompt_version=PROMPT_VERSION,
            analyzed_at=row["analyzed_at"].isoformat(),
        )
    finally:
        conn.close()
