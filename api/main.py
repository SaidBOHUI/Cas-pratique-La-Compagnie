"""
API Ops Assistant — FastAPI
Endpoints:
  GET  /ops/summary?date=YYYY-MM-DD  → Dashboard opérationnel
  POST /ai/analyze?flight_id=...     → Analyse LLM des incidents d'un vol
  GET  /health                       → Health check
"""

import os
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, date
from typing import Optional
from uuid import UUID

import httpx
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Security, Depends, Query
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

load_dotenv()

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://ops:ops@localhost:5432/ops_assistant")
API_KEY = os.getenv("OPS_API_KEY", "dev-key-change-me")
LLM_API_URL = os.getenv("LLM_API_URL", "https://api.openai.com/v1/chat/completions")
LLM_API_KEY = os.getenv("OPENAI_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o")
PROMPT_VERSION = "v1"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Database helper
# ---------------------------------------------------------------------------
def get_conn():
    return psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

async def verify_api_key(key: Optional[str] = Security(api_key_header)):
    if key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    return key


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------
class AiInsight(BaseModel):
    normalized_category: str
    ops_summary: str
    recommended_action: str
    confidence_score: float = Field(ge=0, le=1)

class IncidentAnalysis(BaseModel):
    incident_id: str
    description: str
    insight: AiInsight

class AnalyzeResponse(BaseModel):
    flight_id: str
    insights: list[IncidentAnalysis]
    model_used: str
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
# LLM call (OpenAI) with fallback
# ---------------------------------------------------------------------------
async def call_llm(description: str) -> AiInsight:
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                LLM_API_URL,
                headers={
                    "Authorization": f"Bearer {LLM_API_KEY}",
                    "content-type": "application/json",
                },
                json={
                    "model": LLM_MODEL,
                    "max_tokens": 500,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": description},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()

            text = data["choices"][0]["message"]["content"].strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

            parsed = json.loads(text)
            return AiInsight(**parsed)

    except (httpx.HTTPError, json.JSONDecodeError, KeyError, Exception) as e:
        logger.warning(f"LLM call failed ({type(e).__name__}: {e}), using fallback")
        return fallback_classify(description)


def fallback_classify(description: str) -> AiInsight:
    desc_lower = description.lower()
    rules = [
        (["hydraulic", "engine", "gear", "flap", "pressur", "maintenance"], "mechanical"),
        (["turbulence", "wind", "storm", "ice", "lightning", "weather", "fog"], "weather"),
        (["medical", "allerg", "faint", "sick", "oxygen", "health", "vomi"], "pax_medical"),
        (["unruly", "intoxicat", "fight", "refus", "disrupt"], "pax_behavior"),
        (["security", "unattended", "threat", "bomb", "suspicious"], "security"),
        (["bird", "strike", "ingestion"], "bird_strike"),
        (["baggage", "bag", "gate", "ramp", "ground", "delay", "late"], "ground_ops"),
    ]
    category = "other"
    for keywords, cat in rules:
        if any(kw in desc_lower for kw in keywords):
            category = cat
            break
    return AiInsight(
        normalized_category=category,
        ops_summary=f"[FALLBACK] Incident auto-classified as {category}. Manual review required.",
        recommended_action="Escalate to duty manager for manual assessment.",
        confidence_score=0.3,
    )


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("OPS Assistant API starting up")
    try:
        conn = get_conn()
        conn.close()
        logger.info("Database connection OK")
    except Exception as e:
        logger.error(f"Database connection failed: {e}")
    yield
    logger.info("OPS Assistant API shutting down")

app = FastAPI(title="Ops Assistant API", version="0.1.0", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    try:
        conn = get_conn()
        conn.close()
        return {"status": "healthy", "db": "connected"}
    except Exception:
        raise HTTPException(503, detail="Database unavailable")


@app.get("/ops/summary")
async def ops_summary(date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    """
    Dashboard opérationnel.
    ?date=YYYY-MM-DD filtre sur une journée. Sans date = toutes les données.
    """
    conn = get_conn()
    try:
        cur = conn.cursor()

        date_filter = ""
        params = ()
        if date:
            date_filter = "AND f.sched_dep_utc::date = %s"
            params = (date,)

        # Requête 1 — Vols retardés > 30 min
        cur.execute(f"""
            SELECT f.flight_id, f.route,
                   f.sched_dep_utc, f.actual_dep_utc,
                   ROUND(EXTRACT(EPOCH FROM (f.actual_dep_utc - f.sched_dep_utc)) / 60)::INT AS delay_minutes
            FROM flights f
            WHERE f.actual_dep_utc IS NOT NULL
              AND f.actual_dep_utc > f.sched_dep_utc + INTERVAL '30 minutes'
              {date_filter}
            ORDER BY delay_minutes DESC
        """, params)
        delayed = cur.fetchall()

        # Requête 2 — Incidents par route
        cur.execute(f"""
            SELECT f.route,
                   COUNT(i.id) AS incident_count,
                   ROUND(AVG(i.severity), 1) AS avg_severity
            FROM flights f
            INNER JOIN incidents i ON i.flight_id = f.id
            WHERE 1=1 {date_filter}
            GROUP BY f.route
            ORDER BY incident_count DESC, avg_severity DESC
        """, params)
        by_route = cur.fetchall()

        return {
            "date": date or "all",
            "generated_at": datetime.utcnow().isoformat(),
            "delayed_flights": delayed,
            "incidents_by_route": by_route,
        }
    finally:
        conn.close()


@app.post("/ai/analyze", response_model=AnalyzeResponse)
async def analyze_flight(
    flight_id: str = Query(..., description="Flight ID to analyze"),
    _key: str = Depends(verify_api_key),
):
    """
    Analyse tous les incidents d'un vol via LLM.
    Protégé par API key (header X-API-Key).
    Idempotent : si un incident a déjà un insight, on le retourne.
    """
    conn = get_conn()
    try:
        cur = conn.cursor()

        # Vérifier que le vol existe
        cur.execute("SELECT id FROM flights WHERE flight_id = %s", (flight_id,))
        flight = cur.fetchone()
        if not flight:
            raise HTTPException(404, detail=f"Flight {flight_id} not found")

        # Récupérer tous les incidents du vol
        cur.execute(
            "SELECT id, incident_id, description FROM incidents WHERE flight_id = %s",
            (flight["id"],),
        )
        incidents = cur.fetchall()

        if not incidents:
            raise HTTPException(404, detail=f"No incidents found for flight {flight_id}")

        results = []
        for inc in incidents:
            # Idempotence : vérifier si déjà analysé
            cur.execute("SELECT * FROM ai_insights WHERE incident_id = %s", (inc["id"],))
            existing = cur.fetchone()

            if existing:
                insight = AiInsight(
                    normalized_category=existing["normalized_category"],
                    ops_summary=existing["ops_summary"],
                    recommended_action=existing["recommended_action"],
                    confidence_score=float(existing["confidence_score"]),
                )
            else:
                insight = await call_llm(inc["description"])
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
                """, (
                    str(inc["id"]), insight.normalized_category, insight.ops_summary,
                    insight.recommended_action, insight.confidence_score, LLM_MODEL, PROMPT_VERSION,
                ))
                conn.commit()

            results.append(IncidentAnalysis(
                incident_id=inc["incident_id"],
                description=inc["description"],
                insight=insight,
            ))

        return AnalyzeResponse(
            flight_id=flight_id,
            insights=results,
            model_used=LLM_MODEL,
            analyzed_at=datetime.utcnow().isoformat(),
        )
    finally:
        conn.close()