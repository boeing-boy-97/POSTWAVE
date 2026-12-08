# SocialPilot AI

Social-media intelligence and publishing for brands: connect accounts, analyze, plan, generate, approve, schedule, publish, measure, and improve.

Status: **Stage 1 (FastAPI backend) in progress.** Read [Platform status](#platform-status) and [Known limitations](#known-limitations) before relying on any feature.

> **Transition note.** The FastAPI backend (`backend/app/`) is the target. The legacy Express + Prisma backend (`backend/src/`, `backend/prisma/`) is still in the repository because some screens depend on endpoints it serves that are not yet ported (brand, templates, campaigns, analytics, AI, uploads). Do not deploy from this branch until that is resolved.

## Architecture

| Part | Technology | Location |
| --- | --- | --- |
| Web app | React, TypeScript, Vite, Tailwind, TanStack Query | `frontend/` |
| API | FastAPI, Pydantic, SQLAlchemy 2 | `backend/app/` |
| Publishing worker | Same codebase, `python -m app.workers` | `backend/app/publishing/`, `backend/app/workers/` |
| Database | PostgreSQL (Supabase in production), Alembic migrations | `backend/migrations/` |
| Hosting | Vercel (web, proxies `/api`), Render (API + worker, Docker) | `vercel.json`, `render.yaml`, `Dockerfile` |

Key guarantees enforced by the backend:

- **Approval first.** Nothing publishes without an approved version. Editing approved content creates a new draft and cancels queued work.
- **No duplicate posts.** Each post, version and account has one publishing job with a unique idempotency key.
- **Reconcile before retry.** After a timeout or lost worker, the worker looks for the post on the platform before publishing again. It never blindly retries.
- **Published means confirmed.** A post becomes `PUBLISHED` only when every job holds a provider post id. A request being sent is not enough.
- **Encrypted tokens.** Provider tokens and PKCE verifiers are AES-256-GCM encrypted, bound to their row as associated data, with key rotation support.
- **OAuth 2.0 with PKCE.** State is single-use, expires, and is stored as a hash.
- **No stored social passwords, no scraping.** Only official platform APIs are used.

## Platform status

| Platform | Status |
| --- | --- |
| Instagram, Facebook (Meta) | NOT IMPLEMENTED - connector planned for Stage 2; needs an approved Meta app |
| LinkedIn | NOT IMPLEMENTED - planned; needs LinkedIn Community Management approval |
| YouTube | NOT IMPLEMENTED - planned |
| TikTok | NOT IMPLEMENTED - planned; needs TikTok Content Posting API approval |
| X | NOT IMPLEMENTED - planned |
| Bluesky, Mastodon | NOT IMPLEMENTED - planned |
| Gmail notifications, Telegram | NOT IMPLEMENTED - planned (Stage 3) |

Connecting an account currently returns `501 PLATFORM_NOT_AVAILABLE`. No success is shown for an integration that does not exist.

## Local development

Requirements: Python 3.11+, Node 20+, PostgreSQL 14+.

```bash
# Backend
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp ../.env.example .env           # then fill in JWT_SECRET and ENCRYPTION_KEYS
alembic upgrade head
uvicorn app.main:app --reload --port 8000

# Publishing worker (separate terminal)
python -m app.workers

# Frontend
cd ../frontend
npm ci
npm run dev                       # http://localhost:5173
```

Generate secrets:

```bash
openssl rand -hex 32                       # JWT_SECRET
echo "k1:$(openssl rand -hex 32)"          # ENCRYPTION_KEYS
```

The API refuses to start if a secret is missing, too short, or malformed. There are no fallback values.

## Tests and checks

Tests run against a real PostgreSQL database (migrations applied with Alembic).

```bash
cd backend
export TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/socialpilot_test
ruff check app tests migrations
mypy app
pytest
```

Coverage areas: token vault and AAD binding, PKCE vector, state machine, OAuth state (single use, expiry, platform binding, hashed storage), workspace isolation and roles, publishing safety (reconcile before retry, manual review, lease expiry, retry budget, cancellation, edits), idempotent enqueue, database unique constraints, and the HTTP layer (auth, CORS, error shape, OAuth callback redirects).

## Deployment

**Database.** Create a Supabase project (or any PostgreSQL 14+). Put its connection string in `DATABASE_URL` using the `postgresql+psycopg://` scheme.

**API and worker on Render.** `render.yaml` defines two always-on services built from the same `Dockerfile`:

- `postwave-ai-backend` (web): runs migrations, then starts uvicorn.
- `postwave-ai-worker`: runs the scheduler and publishing queue. Scheduled posts only publish while this service is running.

Both need the same `JWT_SECRET` and `ENCRYPTION_KEYS`. Use paid plans: free instances sleep and cannot run a background worker.

**Frontend on Vercel.** `vercel.json` builds `frontend/` and proxies `/api/*` to the Render API. Set `FRONTEND_URL` and `PUBLIC_API_URL` to your Vercel domain so OAuth redirects return through the proxy.

## Known limitations

- Row-level security policies are not yet applied in PostgreSQL. Workspace isolation is enforced in the service layer and covered by tests. Adding database RLS is planned.
- Password reset is unavailable until email delivery exists (Gmail OAuth, Stage 3). The endpoints return an explicit error.
- Most frontend screens (posts, calendar, accounts, brand, campaigns, templates, analytics, AI) still call the legacy `/api/...` contract. Those calls are not served by the FastAPI backend yet. Connecting them to the new API is Stage 2.
- The legacy backend's brand, template, campaign, analytics, AI, and upload endpoints are not yet ported to FastAPI.

## Documentation

- `docs/AUDIT_2026-12-08.md`: audit findings and the staged plan.
- `docs/REAL_WORLD_SETUP_GUIDE.md`: creating developer apps for each platform.
- `docs/ORVANTA_SOCIALPILOT_REQUIREMENTS.md`: product requirements.

## License

See [LICENSE](LICENSE).
