# ============================================================================
# Dockerfile — API Ops Assistant (FastAPI)
# ============================================================================
# Multi-stage build pour une image légère (~60MB) et sécurisée.
# ============================================================================

# --- Stage 1 : Build des dépendances ---
FROM python:3.12-slim AS builder

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# --- Stage 2 : Image finale ---
FROM python:3.12-slim

# Sécurité : pas de root en runtime
RUN useradd --create-home appuser

WORKDIR /app

# Copier uniquement les packages installés (pas pip, pas le cache)
COPY --from=builder /install /usr/local

# Copier le code applicatif
COPY . .

# Port exposé (Coolify le mappe automatiquement)
EXPOSE 8000

# Switch vers l'utilisateur non-root
USER appuser

# Health check intégré (utilisé par Coolify/Kubernetes)
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Lancement : uvicorn en mode production
# --host 0.0.0.0  → écoute sur toutes les interfaces (requis en container)
# --workers 2     → 2 workers pour un petit prototype (ajuster en prod)
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
