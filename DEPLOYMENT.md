# DataForge — Production Deployment Guide & Zero-Cost Neon Architecture

---

## 1. System Architecture

DataForge targets **$0/month recurring hosting cost** using free tiers with automatic wake-up after inactivity:

```mermaid
flowchart TD
    User["User Browser"] -->|"HTTPS SPA"| Vercel["Vercel Hobby (React + Vite)"]
    User -->|"Email + Password / OTP / EdDSA JWT"| NeonAuth["Neon Managed Better Auth"]
    User -->|"Authenticated Bearer JWT"| Render["Render Free Web Service (FastAPI / Uvicorn)"]

    Render -->|"JWKS Verify EdDSA"| NeonAuth
    Render -->|"SQLAlchemy + psycopg v3 (pooled)"| NeonDB["Neon PostgreSQL (neondb, public schema)"]
    Render -->|"Boto3 S3 path-style"| NeonStore["Neon Object Storage (private bucket)"]
    Render -->|"JSON Completions"| Groq["Groq Free Tier (openai/gpt-oss-120b)"]
```

- **Frontend Hosting:** Vercel Hobby (`https://data-forge-phi-six.vercel.app`)
- **Backend Hosting:** Render Free Web Service (`https://data-forge-h7eg.onrender.com/api/v1`)
- **Database:** Neon PostgreSQL (`1 GB` free, scales to zero after 5 min idle, auto-wakes on query)
- **Authentication:** Neon Managed Better Auth (`60,000 MAU` free, `EdDSA` JWTs, OTP email verification on shared SMTP)
- **Object Storage:** Neon Object Storage (`5 GB` free private S3-compatible bucket via `boto3`, portable to Cloudflare R2 / AWS S3 via env vars)
- **AI Engine:** Groq Free Tier (`openai/gpt-oss-120b`, `100 RPD` / `8,000 TPM`)

---

## 2. Environment Variable Matrix (Placeholders Only)

### Backend Environment Variables (Render Web Service)

| Variable | Description | Placeholder |
| :--- | :--- | :--- |
| `ENVIRONMENT` | Execution mode | `production` |
| `DEBUG` | Disable in production | `false` |
| `DATABASE_URL` | Neon pooled Postgres URL (`-pooler`) | `postgresql://neondb_owner:...@ep-...-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require` |
| `DIRECT_DATABASE_URL` | Neon direct Postgres URL (for Alembic DDL) | `postgresql://neondb_owner:...@ep-....us-east-2.aws.neon.tech/neondb?sslmode=require` |
| `NEON_AUTH_URL` | Managed Better Auth base URL | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech/neondb/auth` |
| `NEON_JWKS_URL` | JWKS public key URL (`EdDSA`) | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech/neondb/auth/.well-known/jwks.json` |
| `NEON_AUTH_ISSUER` | Expected JWT `iss` claim (verified from real session) | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech` |
| `NEON_AUTH_AUDIENCE` | Expected JWT `aud` claim (verified from real session) | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech` |
| `STORAGE_MODE` | Storage adapter (`local` or `s3`) | `s3` |
| `AWS_ENDPOINT_URL_S3` | Branch S3 endpoint | `https://YOUR-BRANCH-ID.storage.us-east-2.aws.neon.tech` |
| `AWS_ACCESS_KEY_ID` | Storage access key (`storage:read` + `storage:write`) | `YOUR_ACCESS_KEY_ID` |
| `AWS_SECRET_ACCESS_KEY` | Storage secret key | `YOUR_SECRET_ACCESS_KEY` |
| `AWS_REGION` | Storage region | `us-east-2` |
| `S3_BUCKET_NAME` | Private bucket name | `data-forge-datasets` |
| `GROQ_API_KEY` | Backend-only Groq API key | `your_groq_api_key_here` |
| `GROQ_MODEL` | Active Groq model | `openai/gpt-oss-120b` |
| `MAX_UPLOAD_SIZE_MB` | Max upload size limit | `25` |
| `RATE_LIMIT_ENABLED` | Enable burst + durable DB daily quotas | `true` |
| `CORS_ORIGINS` | Allowed frontend origins (JSON list) | `["https://data-forge-phi-six.vercel.app"]` |

> [!CAUTION]
> Never set `DATABASE_URL`, `DIRECT_DATABASE_URL`, `AWS_SECRET_ACCESS_KEY`, or `GROQ_API_KEY` in frontend env files or Vercel.

### Frontend Environment Variables (Vercel Project)

| Variable | Description | Placeholder |
| :--- | :--- | :--- |
| `VITE_API_BASE_URL` | Backend API URL | `https://data-forge-h7eg.onrender.com/api/v1` |
| `VITE_NEON_AUTH_URL` | Public Neon Better Auth URL | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech/neondb/auth` |

---

## 3. Runtime Pinning, Lockfile & Local Development Commands

### Render Backend Runtime & Build Configuration (Root Directory: `backend`)
- **Python runtime pin:** `backend/.python-version` (`3.11.9`). Also set `PYTHON_VERSION=3.11.9` in **Render Dashboard → Environment** so production matches local development instead of defaulting to Python 3.14.
- **Build Command (uses reproducible lockfile with Windows-only markers):**
  ```bash
  pip install --upgrade pip && pip install -r requirements.lock
  ```
- **Start Command:**
  ```bash
  python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT
  ```
- **Health Check Path:** `/api/v1/health`

### Run Database Migrations (Uses `DIRECT_DATABASE_URL`, `public` schema only)
```powershell
cd C:\Projects\Data_Forge\backend
$env:ENV_FILE = ".env.neon"
.\venv\Scripts\python.exe -m alembic upgrade head
.\venv\Scripts\python.exe -m alembic current
```

### Start Local Backend with Neon Configuration
```powershell
cd C:\Projects\Data_Forge\backend
$env:ENV_FILE = ".env.neon"
.\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Start Local Frontend with Neon Mode
```powershell
cd C:\Projects\Data_Forge\frontend
npm run dev:neon
```

### Build Frontend (Neon Mode)
```powershell
cd C:\Projects\Data_Forge\frontend
npm run build:neon
```

---

## 4. Security & Quota Architecture

- **Strict fail-closed JWT verification:** Only `EdDSA` (`Ed25519`) tokens signed by `NEON_JWKS_URL` with matching `iss`, `aud`, `exp`, and non-empty `sub` are accepted. Missing server config fails closed with `HTTP 401`.
- **Ownership enforcement:** `datasets.owner_id` is `NOT NULL` and stores the verified JWT `sub`. Automatic adoption of unowned datasets is disabled in all environments. Cross-user access returns `HTTP 404` on all endpoints.
- **Durable daily quota protection:** `quota_usage` table enforces per-user, per-IP (SHA-256 hashed), and global daily caps across Render restarts for `/upload`, `/analyze`, and `/download`, paired with `slowapi` per-minute burst limits.
- **Cold-start resilience:** SQLAlchemy uses `pool_pre_ping=True`, `pool_recycle=300`, `prepare_threshold=None` (PgBouncer safe), and bounded startup retries. The frontend retries only idempotent `GET`/`HEAD` requests (never `POST`/`DELETE`).

---

## 5. Free-Tier Operating Notes

- **Render Free:** Sleeps after 15 minutes idle (`~1 min` cold start); `750` instance hours/month.
- **Neon Postgres:** Scales to zero after 5 minutes idle (`<1s` wake); `1 GB` storage, `100 CU-hrs/mo`, `5 GB` shared public transfer/month.
- **Neon Object Storage (Beta Preview):** `5 GB` private storage/project; egress shares project's `5 GB/mo` transfer. Keep `STORAGE_MODE=s3` portable to switch providers via env vars if limits change.
- **Groq Free:** `openai/gpt-oss-120b` (`100 RPD`, `8,000 TPM` live-verified).
- **Neon Shared SMTP:** Supports numeric OTP verification codes (5-min expiry); click-through links require custom SMTP.

---

## 6. Rollback Strategy

Data Forge has completed the initial production deployment to Neon (`268e18c` frontend auth fix live). Production authentication, upload, storage, AI analysis, and cleaning plan generation are verified; full end-to-end production workflow verification is pending deployment of the dtype-safety, runtime-pinning, and UI warning release.

1. Preserve the pre-migration commit (`dbb0e24`) and legacy Supabase environment variables/project untouched for at least 14 days as rollback insurance.
2. For the complete coordinated Render + Vercel rollback procedure, backup steps (`pg_dump`), and post-rollback checklist, see [docs/ROLLBACK_PLAN.md](docs/ROLLBACK_PLAN.md).
