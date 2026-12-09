# Build from repository root:
#   docker build -f deploy/reader-stack/legal-bridge/Dockerfile -t legal-bridge .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FEEDS_CONFIG_PATH=/app/config/feeds.yaml \
    BRIDGE_CACHE_TTL_SECONDS=1800 \
    BRIDGE_MAX_ENRICH_ITEMS=10

WORKDIR /app

RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[bridge]"

COPY config/feeds.yaml /app/config/feeds.yaml
COPY deploy/reader-stack/legal-bridge/app.py /app/bridge_app.py

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1

CMD ["uvicorn", "bridge_app:app", "--host", "0.0.0.0", "--port", "8000"]
