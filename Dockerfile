# syntax=docker/dockerfile:1

# ── Stage 1: Compile local Tailwind CSS & copy self-hosted vendor assets ────
FROM node:22-slim AS assets
WORKDIR /build

COPY package.json package-lock.json tailwind.config.js ./
RUN npm ci --no-audit --no-fund

COPY assets ./assets
COPY scripts/copy-vendor.mjs ./scripts/copy-vendor.mjs
COPY src/templates ./src/templates
COPY src/static/js ./src/static/js
COPY src/*.py ./src/

RUN npm run build

# ── Stage 2: Minimal Python production runtime ──────────────────────────────
FROM python:3.11-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FLASK_ENV=production \
    DATABASE_PATH=/data/lurniqhub.db \
    BACKUP_DIR=/backups \
    PORT=8000

WORKDIR /app

RUN groupadd --system --gid 10001 lurniq \
    && useradd --system --uid 10001 --gid lurniq --home-dir /app --no-create-home lurniq \
    && mkdir -p /data /backups \
    && chown -R lurniq:lurniq /data /backups /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=lurniq:lurniq src ./src
COPY --chown=lurniq:lurniq scripts/backup_sqlite.py ./scripts/backup_sqlite.py
COPY --from=assets --chown=lurniq:lurniq /build/src/static/css ./src/static/css
COPY --from=assets --chown=lurniq:lurniq /build/src/static/vendor ./src/static/vendor

USER lurniq

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; p = os.getenv('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{p}/health', timeout=4)"

CMD ["gunicorn", "--chdir", "src", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "--timeout", "60", "--access-logfile", "-", "--error-logfile", "-", "app:app"]
