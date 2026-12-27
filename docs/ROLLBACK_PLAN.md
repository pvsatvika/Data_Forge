# Data Forge — Production Rollback Plan (Supabase ↔ Neon Cutover)

> **Security:** Never store real credentials, passwords, JWTs, API keys, or connection strings in this document or in Git. Use placeholders only.

---

## 1. Verified Baseline Identifiers (Pre-Cutover)

| Item | Value |
| :--- | :--- |
| Original production commit (`main` / `origin/main` / migration base) | `dbb0e24dca8ffc6807cf566acff03ecded4b0a75` (`dbb0e24`) |
| Migration branch | `feat/neon-migration` |
| Production frontend URL (Vercel Hobby) | `https://data-forge-phi-six.vercel.app` |
| Production backend URL (Render Free) | `https://data-forge-h7eg.onrender.com/api/v1` |
| Render dashboard branch / deployed SHA / auto-deploy | `UNKNOWN` *(verify manually in Render Dashboard → Settings → Build & Deploy)* |
| Vercel dashboard production branch / deployed SHA / preview triggers | `UNKNOWN` *(verify manually in Vercel Dashboard → Settings → Git)* |
| GitHub Actions workflows | None (`.github/` absent) |
| Render blueprint (`render.yaml`) | None |

---

## 2. Original Production Build & Start Commands

- **Render Backend (Root Directory: `backend`):**
  - Build: `pip install -r requirements.txt`
  - Start: `python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT`
  - Health Check: `/api/v1/health`
- **Vercel Frontend (Root Directory: `frontend`):**
  - Build: `npm run build`
  - Output: `dist`

---

## 3. Original Supabase Environment Variable Names (No Values)

Before switching Render/Vercel to Neon in Phase 7B, record your current values privately (password manager / encrypted offline note):

- **Render (Backend):** `ENVIRONMENT`, `PROJECT_NAME`, `VERSION`, `DEBUG`, `GROQ_API_KEY`, `GROQ_MODEL`, `SUPABASE_URL`, `SUPABASE_JWT_SECRET`, `SUPABASE_AUDIENCE`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET`, `STORAGE_MODE` (`supabase`), `DATABASE_URL` (Supabase Postgres), `CORS_ORIGINS`, `MAX_UPLOAD_SIZE_MB`
- **Vercel (Frontend):** `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`

*(Keep the existing Supabase project untouched and unpaused for at least 14 days post-cutover.)*

---

## 4. Immediate Rollback Triggers

Trigger rollback immediately if any of the following occurs after cutover:
1. `/api/v1/health` fails repeatedly or returns `5xx` for >5 minutes.
2. Neon Auth login, Email OTP verification, or JWT verification fails for valid users.
3. Authenticated API calls return unexpected `401` / `403` / `500` errors.
4. S3 upload, download, profiling, cleaning execution, or rollback fails with storage errors.
5. Any cross-user data exposure or authentication bypass is suspected.
6. Unexpected Neon quota exhaustion (`HTTP 402`) blocks core app access.

---

## 5. Coordinated Rollback Procedure (<5 Minutes)

Always roll back **frontend and backend together** so the auth SDK and JWT verifier match.

### Step 1 — Backend Rollback (Render)
1. Render Dashboard → Data Forge backend service → **Environment**: restore the saved original Supabase variable set (`DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_JWT_SECRET`, `SUPABASE_AUDIENCE`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET`, `STORAGE_MODE=supabase`, and existing `GROQ_*` / `CORS_ORIGINS`).
2. **Events / Deploys**: select the last verified pre-cutover deploy (commit **`dbb0e24`**) and click **Rollback / Redeploy**.
3. Wait until `/api/v1/health` returns `HTTP 200`.

### Step 2 — Frontend Rollback (Vercel)
1. Vercel Dashboard → Data Forge frontend project → **Settings → Environment Variables**: restore `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, and `VITE_SUPABASE_PUBLISHABLE_KEY`.
2. **Deployments**: promote/redeploy the last verified pre-cutover deployment (commit **`dbb0e24`**) so env vars bake into the SPA bundle.

### Step 3 — Protect Any Post-Cutover Neon Writes (Zero Silent Data Loss)
- **Do NOT delete or reset Neon** during rollback.
- Before switching users back or retrying Neon later, export a snapshot of `public` tables via `DIRECT_DATABASE_URL`:
  ```powershell
  pg_dump "$env:DIRECT_DATABASE_URL" --schema=public --data-only --file=neon_post_cutover_backup.sql
  ```
- Keep the `data-forge-datasets` S3 bucket untouched so any files uploaded during cutover remain recoverable.

---

## 6. Post-Rollback Verification Checklist

1. `GET https://data-forge-h7eg.onrender.com/api/v1/health` → `HTTP 200`.
2. `GET https://data-forge-phi-six.vercel.app/` → `HTTP 200` (landing page renders).
3. Unauthenticated `GET https://data-forge-h7eg.onrender.com/api/v1/datasets` → `HTTP 401`.
4. Sign in with an existing Supabase test account → dashboard loads and `/api/v1/datasets` returns `HTTP 200`.
5. Confirm browser DevTools Console has zero errors and `Authorization` header flows cleanly.
6. Confirm Neon data & S3 objects remain intact for post-mortem diagnosis.
