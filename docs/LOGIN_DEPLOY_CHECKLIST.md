# Login deploy checklist (postewave.vercel.app)

Use this when sign-in fails in production. Work top to bottom and stop at the first failing step.

## Verified state (Vercel project `postewave`, checked 2026-12-08)

- Project root directory is `frontend`. Vercel reads `frontend/vercel.json`, which sets the build to
  `npm install` / `npm run build` / `dist`. It also rewrites `/api/(.*)` to
  `https://post-ai-kuip.onrender.com/api/$1` and serves `index.html` for other routes.
- The root `vercel.json` has the same rewrite. It is used only if the root directory is ever changed to `/`.
- Production deployment `dpl_AwQrzFxhAaTzFtftiZRj9Xs6WTe9` is READY and built from commit `bec16b5`.

## Step 1: Vercel rewrite reaches the backend

    scripts/smoke_auth.sh https://postewave.vercel.app

- `GET /api/health` returns 200 JSON: the rewrite and backend work.
- `text/html` 404 on `/api/*`: the rewrite did not apply. Check the Vercel project root directory.
- `502` or `503`: the Render host is down, asleep, or the hostname is wrong.
- JSON 404 `NOT_FOUND` from the app: Render is running an old build. Go to step 2.

## Step 2: Render service (`postwave-ai-backend`)

1. The backend service URL is `https://post-ai-kuip.onrender.com` (confirmed by the owner, 2026-12-08). If it changes,
   update the `/api/(.*)` destination in both `frontend/vercel.json` and `vercel.json`.
2. The service is connected to `boeing-boy-97/post-ai`, branch `main`, runtime Docker, Dockerfile `./Dockerfile`.
3. The latest deploy is commit `bec16b5` or later. Redeploy if it is older.
4. Deploy logs show `alembic upgrade head` finished and `Uvicorn running`. A failed migration stops the container.
5. Plan is Starter or higher. The worker needs an always-on instance.

## Step 3: Required environment variables (Render web service)

| Variable | Notes |
| --- | --- |
| `APP_ENV` | `production` |
| `DATABASE_URL` | `postgresql+psycopg://...` (Supabase pooler or direct) |
| `JWT_SECRET` | 32+ random characters |
| `ENCRYPTION_KEYS` | `k1:<64 hex>`; generate with `openssl rand -hex 32` |
| `ENCRYPTION_ACTIVE_KEY_ID` | `k1` |
| `FRONTEND_URL` | `https://postewave.vercel.app` (CORS and redirects) |
| `PUBLIC_API_URL` | `https://postewave.vercel.app` (OAuth callbacks go through the rewrite) |

Optional: `OPENAI_API_KEY`, `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` (set together), `META_APP_ID` and `META_APP_SECRET`.

## Step 4: Full login test with a real account

    TEST_EMAIL=you@example.com TEST_PASSWORD='...' scripts/smoke_auth.sh https://postewave.vercel.app

All checks must pass. The sign-in, `/api/auth/me`, and `/api/workspaces` steps then prove a real session works.
Do not paste passwords or tokens into logs or chat.
