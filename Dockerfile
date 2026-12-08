# SocialPilot AI production image.
#
# One image runs two processes (choose the command per service):
#   web:    sh -c "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT"
#   worker: python -m app.workers        (scheduler + publishing queue; must be always-on)
#
# The built frontend is served by the API when SERVE_FRONTEND_DIR points at it.

FROM node:20-alpine AS frontend
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

RUN useradd --create-home --uid 10001 appuser

COPY backend/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY backend/app ./app
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./alembic.ini
COPY --from=frontend /build/dist ./frontend-dist

ENV SERVE_FRONTEND_DIR=/app/frontend-dist
USER appuser
EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
