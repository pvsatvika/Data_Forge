# Data Forge

**AI-assisted data cleaning platform built on one core guarantee: the LLM recommends, deterministic code executes, and humans approve before anything changes.**

[![Live Demo](https://img.shields.io/badge/Live%20Demo-Vercel-000000?logo=vercel)](https://data-forge-phi-six.vercel.app)
[![Backend API](https://img.shields.io/badge/API-FastAPI%20on%20Render-009688?logo=fastapi)](https://data-forge-h7eg.onrender.com/docs)
[![Database](https://img.shields.io/badge/Database-Neon%20PostgreSQL-00E599?logo=postgresql)](https://neon.tech)
[![Tests](https://img.shields.io/badge/Tests-139%20backend%20%2B%2010%20frontend%20passed-2ea44f)](#testing--verified-results)

- **Live Application:** https://data-forge-phi-six.vercel.app
- **Backend API Base:** https://data-forge-h7eg.onrender.com/api/v1
- **Interactive API Docs (Swagger):** https://data-forge-h7eg.onrender.com/docs
- **Health Check:** https://data-forge-h7eg.onrender.com/api/v1/health

> **Production Cutover Status:** Data Forge has migrated from Supabase to **Neon (PostgreSQL, Managed Better Auth, and private S3-compatible Object Storage)** while retaining Vercel, Render, and Groq. Production deployment and authentication are **verified live**; full end-to-end production workflow testing is **pending**. See [docs/ROLLBACK_PLAN.md](docs/ROLLBACK_PLAN.md) for the preserved historical rollback plan.

---

## Table of Contents

- [Problem Statement & Solution](#problem-statement--solution)
- [Key Features & Technical Differentiators](#key-features--technical-differentiators)
- [Technology Stack](#technology-stack)
- [System Architecture](#system-architecture)
- [Data-Cleaning Workflow](#data-cleaning-workflow)
- [AI-Assisted Planning vs. Deterministic Execution](#ai-assisted-planning-vs-deterministic-execution)
- [Dry-Run Simulation, Loss Estimation & Human Approval](#dry-run-simulation-loss-estimation--human-approval)
- [Authentication, Isolation & Security Architecture](#authentication-isolation--security-architecture)
- [Versioning, Validation & Rollback](#versioning-validation--rollback)
- [Key Engineering Decisions](#key-engineering-decisions)
- [Repository Structure](#repository-structure)
- [Local Development Setup](#local-development-setup)
- [Environment Variables](#environment-variables)
- [Testing & Verified Results](#testing--verified-results)
- [Deployment Architecture & Known Limitations](#deployment-architecture--known-limitations)
- [Additional Documentation](#additional-documentation)

---

## Problem Statement & Solution

Real-world CSV and Excel datasets routinely suffer from missing values, duplicate rows, inconsistent capitalization, malformed emails and phone numbers, mixed data types, and erratic date formats. Cleaning them manually with one-off scripts is slow, hard to audit, and rarely reversible—while letting an LLM directly mutate raw data or execute generated Python introduces hallucination, data-loss, and code-execution risks.

**Data Forge** separates *understanding* from *execution*:
1. Deterministic profiling extracts compact statistical metadata (never raw unbounded rows).
2. **Groq AI** (`openai/gpt-oss-120b`) returns a strict JSON recommendation referencing only pre-approved operations.
3. An **in-memory dry-run simulator** computes cell diffs and a transparent **Information Loss Index** before any file is written.
4. A **human approval gate** requires explicit confirmation (including per-transformation selection) before execution is unlocked.
5. **Allow-listed Python functions** execute the approved plan, an automated **validation suite** blocks bad commits, and **immutable Parquet versions** with SHA-256 hashes enable safe rollback.

---

## Key Features & Technical Differentiators

- **LLM Decides, Code Executes:** Zero `eval()`, `exec()`, or AI-generated scripts. AI outputs are parsed, validated, and constrained to 10 allow-listed transformation functions with strict server-side parameter checks.
- **Dry-Run Simulation & Transparent Loss Index:** Users preview affected rows, cell-level diffs, and a weighted Information Loss Index (`0.0`–`1.0`) before approving execution.
- **Human-in-the-Loop Approval Gate:** Execution is blocked server-side until a plan is explicitly approved; users can select a subset of recommended transformations, and changing selection invalidates prior approval.
- **Immutable Parquet Versioning & SHA-256 Rollback:** Every committed version (`v0`, `v1`, ...) is stored as an immutable Parquet object with a recorded SHA-256 hash. Rollback verifies hash integrity before shifting the active version pointer.
- **Multi-Tenant Security & Fail-Closed Auth:** Strict `EdDSA` (`Ed25519`) JWKS JWT verification (`iss`, `aud`, `exp`, `sub`, `kid`), per-user `owner_id` enforcement returning `HTTP 404` on cross-user access, and zero automatic adoption of unowned datasets.
- **Race-Safe Two-Phase Deletion:** Full dataset deletion marks `status="deleting"`, blocks mutations with `HTTP 409`, re-checks row state via `.populate_existing()` + PostgreSQL `FOR UPDATE` before commits, cleans up mid-flight storage objects on abort, and removes S3 objects before metadata so failures remain safely retryable.
- **Durable Free-Tier Quota Protection:** Atomic conditional SQL counters (`quota_usage` table) enforce per-user, per-IP (SHA-256 hashed), and global daily caps across server restarts, paired with `slowapi` per-minute burst limits.
- **Portable Storage Abstraction:** A single `StorageService` supports private S3-compatible buckets via `boto3` (path-style SigV4) in production and local filesystem storage in automated tests.

---

## Technology Stack

| Layer | Technology |
| :--- | :--- |
| **Frontend** | React 18, TypeScript 5.2, Vite 6.4, React Router 7, Tailwind CSS 3.4, Axios, Recharts, Lucide Icons, ESLint 9 |
| **Frontend Auth SDK** | `@neon/neon-js` (Neon Managed Better Auth, React adapter, automatic JWT refresh) |
| **Backend** | Python 3.11, FastAPI, Uvicorn, Pydantic v2, pydantic-settings |
| **Data & Profiling** | Pandas, DuckDB, PyArrow (Parquet serialization with mixed-type safety), openpyxl |
| **AI Reasoning** | Groq API (`openai/gpt-oss-120b` default, structured JSON validation & prompt-injection defense) |
| **Database & Migrations** | Neon PostgreSQL (`neondb`, pooled runtime + direct DDL), SQLAlchemy 2, `psycopg` v3, Alembic |
| **Authentication** | Neon Managed Better Auth (email/password, numeric OTP verification, `EdDSA` JWTs via JWKS) |
| **Object Storage** | Neon Object Storage (private S3-compatible bucket via `boto3`); local filesystem mode for tests |
| **Security & Quotas** | `PyJWT[crypto]`, `cryptography`, `slowapi`, atomic SQL `quota_usage` table |
| **Hosting** | Vercel Hobby (frontend SPA), Render Free Web Service (FastAPI API), GitHub |

---

## System Architecture

```mermaid
flowchart TD
    User["User Browser"] -->|"HTTPS SPA"| Vercel["Vercel Hobby (React + Vite + TS)"]
    User -->|"Signup, OTP, Login, EdDSA JWT"| NeonAuth["Neon Managed Better Auth"]
    User -->|"REST API + Bearer JWT"| Render["Render Free (FastAPI / Uvicorn)"]

    Render -->|"JWKS Verify (EdDSA / iss / aud / exp / sub)"| NeonAuth
    Render -->|"SQLAlchemy + psycopg v3 (pooled)"| NeonDB["Neon PostgreSQL (public schema)"]
    Render -->|"Boto3 S3 (path-style SigV4)"| NeonS3["Neon Object Storage (private bucket)"]
    Render -->|"Compact Profile JSON (no raw rows)"| Groq["Groq API (openai/gpt-oss-120b)"]

    Alembic["Alembic Migrations (manual DDL)"] -->|"DIRECT_DATABASE_URL"| NeonDB
```

- **Decoupled auth & API trust boundary:** The browser authenticates directly with Neon Managed Better Auth and attaches short-lived `EdDSA` JWTs (`Authorization: Bearer <token>`) to FastAPI requests. FastAPI verifies signatures independently against `NEON_JWKS_URL`.
- **Two database endpoints:** Runtime traffic uses Neon's PgBouncer-pooled URL (`DATABASE_URL`, with `prepare_threshold=None`); schema migrations (`alembic upgrade head`) use the direct endpoint (`DIRECT_DATABASE_URL`) and target the `public` schema only—never modifying `neon_auth`.

---

## Data-Cleaning Workflow

```mermaid
flowchart LR
    U["1. Upload (CSV/XLSX)"] --> P["2. Profile (Deterministic)"]
    P --> A["3. Analyze (Groq AI)"]
    A --> PL["4. Plan (Risk-Tagged)"]
    PL --> S["5. Simulate (Dry Run + Loss Index)"]
    S --> AP["6. Approve (Human Gate)"]
    AP --> EX["7. Execute (Allow-Listed Python)"]
    EX --> V["8. Validate (5 Checks)"]
    V -->|"PASS / WARN"| C["9. Commit (Immutable Parquet vN)"]
    V -->|"FAIL"| AB["Abort (Active Version Unchanged)"]
    C --> D["Download (CSV-Safe) / Rollback (SHA-256)"]
```

See [docs/WORKFLOW.md](docs/WORKFLOW.md) for stage-by-stage behavior.

---

## AI-Assisted Planning vs. Deterministic Execution

| Responsibility | Groq AI (`openai/gpt-oss-120b`) | Deterministic Python Engine |
| :--- | :--- | :--- |
| Input | Compact statistical profile summary (types, null/unique ratios, patterns) | Actual dataset DataFrame & validated plan parameters |
| Output | Structured JSON recommendations with confidence & rationale | Transformed DataFrame, cell diffs, validation report, Parquet artifact |
| Code execution | **Never** | Pre-compiled allow-listed functions only |
| Error handling | Clamped confidence, JSON validation, allow-list rejection, graceful timeout/429 handling | Aborts version commit on validation `FAIL` |

**Allow-listed operations** (defined in `backend/app/transformations/registry.py`):

| Operation | Purpose | Server-Side Parameter Validation |
| :--- | :--- | :--- |
| `trim_whitespace` | Strip leading/trailing whitespace | Column existence check |
| `lowercase` | Lowercase text values | Column existence check |
| `uppercase` | Uppercase text values | Column existence check |
| `normalize_email` | Standardize email formatting | Column existence check |
| `normalize_phone` | Standardize phone numbers | Column existence check |
| `fill_missing` | Impute null values | `strategy` in `{constant, mean, median, mode}`; numeric type check for `constant` |
| `replace_values` | Map specific values | Non-empty dictionary `mapping` |
| `convert_type` | Cast column type | `target_type` in `{string, integer, float, boolean, date}` |
| `normalize_dates` | Standardize to ISO `YYYY-MM-DD` | Column existence check |
| `remove_duplicates` | Drop duplicate records | Row-level deduplication |

---

## Dry-Run Simulation, Loss Estimation & Human Approval

Before execution, `POST /api/v1/preview/{dataset_id}` runs the selected cleaning plan on an **in-memory copy** of the dataset and computes:
- Per-operation row and cell impact estimates
- Sample cell-level diffs (`old_value` → `new_value`)
- Risk summary (`LOW`, `MEDIUM`, `HIGH`)
- The project-defined **Information Loss Index** (`0.0` to `1.0`, implemented in `backend/app/loss_estimation/calculator.py`):

$$\text{Loss Index} = \min\left(1.0,\; 0.50 \times \frac{\text{Rows Removed}}{\text{Original Rows}} + 0.35 \times \frac{\text{Values Nullified}}{\text{Total Cells}} + 0.15 \times \frac{\text{Cells Changed}}{\text{Total Cells}}\right)$$

Execution (`POST /api/v1/execute/{dataset_id}`) is rejected unless the plan is explicitly approved via `POST /api/v1/plan/{plan_id}/approve`.

---

## Authentication, Isolation & Security Architecture

- **Strict fail-closed JWT verification (`backend/app/security/auth.py`):** Accepts only `EdDSA` tokens signed by `NEON_JWKS_URL`. Explicitly requires and verifies `signature`, `exp`, `iss`, `aud`, `sub`, and `kid`. Missing server auth configuration fails closed with `HTTP 401`.
- **Dataset ownership isolation:** `datasets.owner_id` stores the verified JWT `sub` (`NOT NULL`). Cross-user or unowned lookups return `HTTP 404` across every dataset endpoint (hiding resource existence). Automatic adoption of unowned datasets is disabled in all environments.
- **Upload hardening (`backend/app/security/file_validation.py`):**
  - 25 MB upload limit, extension allow-list (`.csv`, `.xlsx`), filename path-traversal sanitization, binary/null-byte check for CSV.
  - Bounded ZIP archive validation before `openpyxl` parses `.xlsx` files (sized for Render's 512 MB RAM): max `500` entries, max `100 MB` uncompressed size, max `100:1` compression ratio, rejects encrypted entries, unsafe member paths, and archives missing Excel structure.
- **CSV formula injection protection:** Cleaned exports (`v >= 1`) neutralize spreadsheet formula prefixes (including headers and leading whitespace/control characters). Original `v0` files remain byte-for-byte immutable for SHA-256 integrity, with a UI safety warning before download.
- **Race-safe dataset deletion:** `DELETE /api/v1/datasets/{id}` marks `status="deleting"`, returns `HTTP 409 Conflict` on concurrent processing/mutation routes, deletes S3 objects before metadata (retryable on `503`), and guards versioning commits with `.populate_existing()` + PostgreSQL `FOR UPDATE` locks and compensating object cleanup if deletion starts mid-upload.
- **Rate limiting & durable quotas (`backend/app/security/quota.py`):** Atomic conditional SQL updates on `quota_usage` (per-user, SHA-256 hashed per-IP, and global daily UTC limits) survive restarts; `slowapi` enforces burst caps (`10/min` upload, `8/min` AI analyze, `30/min` download).
- **CORS & secret isolation:** Strict `CORS_ORIGINS` allow-list; backend secrets (`DATABASE_URL`, `AWS_SECRET_ACCESS_KEY`, `GROQ_API_KEY`) never enter frontend bundles or `VITE_*` variables.

---

## Versioning, Validation & Rollback

### Automated Validation Suite (`backend/app/validation/engine.py`)
Every execution runs **5 deterministic checks** before committing a new version:
1. `SCHEMA_PRESERVATION` (`FAIL` if any original column is missing)
2. `DATA_LOSS_CHECK` (`FAIL` if actual rows removed exceed `2×` the dry-run estimate and `> 5` rows)
3. `UNIQUENESS` (`WARN` if likely identifier columns still contain duplicates)
4. `FORMAT_CHECK` (`WARN` if likely email columns fall below a `50%` regex match ratio)
5. `TRANSFORMATION_CONSISTENCY` (`FAIL` if `trim_whitespace` leaves untrimmed values)

A `FAIL` result aborts the version commit and preserves the previous active version.

### Immutable Parquet Versioning & Rollback (`backend/app/versioning/manager.py`)
- Version objects are stored at `datasets/{dataset_id}/versions/v{n}.parquet` (private S3 bucket or local disk) with recorded SHA-256 hashes and up to 100 cell-level `change_logs` entries per version.
- Mixed-type object columns are normalized safely on an in-memory copy before PyArrow Parquet serialization without mutating source values.
- `POST /api/v1/rollback/{dataset_id}` downloads the target Parquet file, **verifies its SHA-256 hash**, updates `datasets.current_version`, and logs a `rollback_events` audit record.
- `POST /api/v1/history/{dataset_id}/clear` clears audit logs and non-active intermediate versions while preserving `v0` and the active version; `DELETE /api/v1/datasets/{dataset_id}` permanently removes the entire dataset and its storage objects.

---

## Key Engineering Decisions

| Decision | Tradeoff / Rationale |
| :--- | :--- |
| **Allow-listed operations instead of AI-generated code** | Narrower ad-hoc flexibility, vastly higher safety, auditability, and deterministic reproducibility. |
| **Compact profile stats sent to Groq instead of raw rows** | Keeps token usage within Groq's free `8,000 TPM` limit and avoids sending raw user data to external LLM APIs. |
| **Neon pooled runtime + direct Alembic URLs** | Transaction pooling (`prepare_threshold=None`) scales safely on serverless Postgres while direct connections handle DDL reliably. |
| **Portable Boto3 S3 adapter (`STORAGE_MODE=s3 \| local`)** | Zero lock-in to Neon Object Storage (can switch to Cloudflare R2 / AWS S3 via env vars); fast offline tests in `local` mode. |
| **Database-backed `quota_usage` + `slowapi`** | In-memory rate limiters reset on Render sleep/restarts; atomic conditional SQL updates preserve daily caps across restarts and concurrency. |
| **Two-phase delete (`status="deleting"` → S3 → DB)** | Avoids holding DB locks across network S3 calls while preventing orphaned cloud objects and aborting mid-flight uploads safely. |
| **Delete returns `404` on cross-user access** | Prevents dataset ID enumeration across tenants. |
| **Keep `v0` byte-for-byte immutable** | Preserves cryptographic SHA-256 integrity of the original upload; formula neutralization applies to generated exports (`v >= 1`) with an explicit download warning for `v0`. |

---

## Repository Structure

```text
Data_Forge/
├── backend/
│   ├── .python-version           # Pins Render backend runtime to Python 3.11.9
│   ├── alembic/                  # Versioned DB migrations (public schema only)
│   │   └── versions/
│   │       └── 0001_initial_schema.py
│   ├── alembic.ini
│   ├── requirements.txt          # Top-level dependencies
│   ├── requirements.lock         # Exact verified lockfile (with win32 markers)
│   ├── .env.example
│   └── app/
│       ├── ai/                   # Groq client, prompt-injection defense, JSON validation
│       ├── api/routes/           # health.py & dataset.py REST endpoints (/api/v1)
│       ├── config/               # settings.py (explicit ENV_FILE, override=False)
│       ├── db/                   # SQLAlchemy models (8 tables), pooled/direct engines, retry helper
│       ├── loss_estimation/      # Dry-run simulator & Information Loss Index calculator
│       ├── models/               # Pydantic request/response schemas
│       ├── planning/             # Cleaning plan builder & risk classification
│       ├── profiling/            # Deterministic CSV/XLSX profiling
│       ├── security/             # EdDSA JWKS auth, file/ZIP/CSV validation, atomic quotas
│       ├── storage/              # Portable S3 (Boto3) & local filesystem adapter
│       ├── transformations/      # 10 allow-listed deterministic functions & registry
│       ├── validation/           # 5-check pre-commit validation suite
│       ├── versioning/           # Immutable Parquet versioning, concurrency guards & rollback
│       └── main.py               # FastAPI app, CORS, exception handlers, startup DB retry
├── frontend/
│   ├── public/                   # Static icons & landing assets
│   ├── src/
│   │   ├── components/           # Navbar, Sidebar, WorkflowStepper, ProtectedRoute
│   │   ├── context/              # AuthContext (Neon Better Auth), ThemeContext
│   │   ├── hooks/                # useDataset
│   │   ├── pages/                # Landing, Login, Register, Dashboard, Datasets, Profile,
│   │   │                         # AIAnalysis, CleaningPlan, Preview, Validation, History
│   │   ├── services/             # api.ts (Axios + token refresh + idempotent retries), auth.ts
│   │   ├── types/                # TypeScript domain interfaces
│   │   └── utils/                # Formatting helpers
│   ├── eslint.config.js          # ESLint 9 flat config
│   ├── package.json
│   ├── vite.config.ts
│   └── .env.example
├── tests/                        # 107 automated pytest tests (isolated SQLite + local storage)
├── docs/
│   ├── API_DESIGN.md             # Full REST endpoint, auth, quota & status-code reference
│   ├── ARCHITECTURE.md           # Deep-dive system, schema & security architecture
│   ├── ROLLBACK_PLAN.md          # Preserved cutover & Supabase rollback procedure
│   └── WORKFLOW.md               # 10-stage workflow specification
├── DEPLOYMENT.md                 # Cloud architecture, env matrix & free-tier notes
├── .env.example                  # Root placeholder template
├── .gitignore
├── vercel.json
└── README.md
```

---

## Local Development Setup

### Prerequisites
- **Python 3.11+**
- **Node.js 20+** and **npm**
- **Git**

### Option A: Windows (PowerShell)

```powershell
# 1. Clone repository
git clone https://github.com/pvsatvika/Data_Forge.git
cd Data_Forge

# 2. Backend virtual environment & dependencies
cd backend
python -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. Configure environment (copy template and fill in values)
Copy-Item .env.example .env.neon   # or .env for local SQLite + local storage
# Edit .env.neon with your Neon PostgreSQL, Better Auth, S3, and Groq credentials

# 4. Run database migrations (Neon/PostgreSQL mode; uses DIRECT_DATABASE_URL)
$env:ENV_FILE = ".env.neon"
.\venv\Scripts\python.exe -m alembic upgrade head

# 5. Start backend API (loopback)
.\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

In a second PowerShell terminal:

```powershell
cd Data_Forge\frontend
npm ci
Copy-Item .env.example .env.neon   # set VITE_API_BASE_URL=http://127.0.0.1:8000/api/v1 and VITE_NEON_AUTH_URL
npm run dev:neon                   # starts Vite on http://localhost:5173
```

### Option B: Linux / macOS (`bash` / `zsh`)

```bash
# 1. Clone repository
git clone https://github.com/pvsatvika/Data_Forge.git
cd Data_Forge

# 2. Backend virtual environment & dependencies
cd backend
python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env.neon          # or .env for local SQLite + local storage
# Edit .env.neon with your credentials

# 4. Run database migrations (Neon/PostgreSQL mode)
ENV_FILE=.env.neon ./venv/bin/alembic upgrade head

# 5. Start backend API
ENV_FILE=.env.neon ./venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

In a second terminal:

```bash
cd Data_Forge/frontend
npm ci
cp .env.example .env.neon          # set VITE_API_BASE_URL=http://127.0.0.1:8000/api/v1 and VITE_NEON_AUTH_URL
npm run dev:neon
```

---

## Environment Variables

Templates with placeholders only: [.env.example](.env.example), [backend/.env.example](backend/.env.example), and [frontend/.env.example](frontend/.env.example). **Never commit real `.env` or `.env.*` files.**

### Backend (Render / `backend/.env.neon`)

| Variable | Purpose | Example Placeholder |
| :--- | :--- | :--- |
| `ENVIRONMENT` | Runtime mode (`development`, `production`, `testing`) | `production` |
| `DEBUG` | FastAPI/Uvicorn debug flag (`false` in production) | `false` |
| `DATABASE_URL` | Pooled Neon PostgreSQL URL (`-pooler`) | `postgresql://neondb_owner:YOUR_PASSWORD@ep-YOUR-ENDPOINT-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require` |
| `DIRECT_DATABASE_URL` | Direct Neon PostgreSQL URL (Alembic DDL) | `postgresql://neondb_owner:YOUR_PASSWORD@ep-YOUR-ENDPOINT.us-east-2.aws.neon.tech/neondb?sslmode=require` |
| `NEON_AUTH_URL` | Neon Managed Better Auth base URL | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech/neondb/auth` |
| `NEON_JWKS_URL` | `EdDSA` JWKS endpoint URL | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech/neondb/auth/.well-known/jwks.json` |
| `NEON_AUTH_ISSUER` | Expected JWT `iss` claim | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech` |
| `NEON_AUTH_AUDIENCE` | Expected JWT `aud` claim | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech` |
| `STORAGE_MODE` | `s3` (production) or `local` (tests/offline dev) | `s3` |
| `AWS_ENDPOINT_URL_S3` | S3-compatible endpoint URL | `https://YOUR-BRANCH-ID.storage.us-east-2.aws.neon.tech` |
| `AWS_ACCESS_KEY_ID` | Storage access key | `YOUR_STORAGE_ACCESS_KEY_ID` |
| `AWS_SECRET_ACCESS_KEY` | Storage secret key | `YOUR_STORAGE_SECRET_ACCESS_KEY` |
| `AWS_REGION` | Storage region | `us-east-2` |
| `S3_BUCKET_NAME` | Private bucket name | `data-forge-datasets` |
| `GROQ_API_KEY` | Backend-only Groq API key | `your_groq_api_key_here` |
| `GROQ_MODEL` | Groq model identifier | `openai/gpt-oss-120b` |
| `MAX_UPLOAD_SIZE_MB` | Maximum upload file size | `25` |
| `RATE_LIMIT_ENABLED` | Enable burst + durable DB daily quotas | `true` |
| `CORS_ORIGINS` | Allowed origins (JSON array or comma-separated) | `["https://data-forge-phi-six.vercel.app"]` |

*Optional daily quota overrides (defaults in `backend/app/config/settings.py`):* `GROQ_USER_DAILY_LIMIT` (`15`), `GROQ_IP_DAILY_LIMIT` (`20`), `GROQ_GLOBAL_DAILY_LIMIT` (`85`), `UPLOAD_USER_DAILY_LIMIT` (`25`), `UPLOAD_IP_DAILY_LIMIT` (`40`), `UPLOAD_GLOBAL_DAILY_LIMIT` (`150`), `DOWNLOAD_USER_DAILY_LIMIT` (`60`), `DOWNLOAD_IP_DAILY_LIMIT` (`100`), `DOWNLOAD_GLOBAL_DAILY_LIMIT` (`400`).

### Frontend (Vercel / `frontend/.env.neon`)

| Variable | Purpose | Example Placeholder |
| :--- | :--- | :--- |
| `VITE_API_BASE_URL` | Public FastAPI API base URL | `https://data-forge-h7eg.onrender.com/api/v1` |
| `VITE_NEON_AUTH_URL` | Public Neon Better Auth URL | `https://YOUR-AUTH-ENDPOINT.neonauth.us-east-2.aws.neon.tech/neondb/auth` |

---

## Testing & Verified Results

### Run Tests & Checks Locally

```powershell
# Backend test suite (uses isolated temporary SQLite DB & local storage — never touches Neon)
backend\venv\Scripts\python.exe -m pytest tests -v --tb=short

# Frontend lint, type check, and production builds
npm --prefix frontend run lint
frontend\node_modules\.bin\tsc.cmd -p frontend/tsconfig.json --noEmit
npm --prefix frontend run build
npm --prefix frontend run build:neon

# Dependency vulnerability audits
npm --prefix frontend audit
```

### Verified Local Results

| Verification | Result | Notes |
| :--- | :--- | :--- |
| **Backend pytest suite** | **`139 passed, 2 warnings`** | Covers profiling, AI validation/injection defense, strict JWT & cross-user isolation, dtype-safe `Int64`/`Float64`/strict `boolean`/`datetime64` transformations, large-integer `>2^53` precision guards, sequential `convert_type` tracking, preview-vs-execution parity, `422` incompatible-plan errors, sanitized `500` CORS handling, XLSX zip-bomb & CSV formula guards, atomic quotas, S3 sanitized logging, mid-upload deletion races, versioning, validation, and rollback. Non-blocking deprecation warnings: `httpx`/`httpx2` and `HTTP_422_UNPROCESSABLE_ENTITY`. |
| **Frontend auth regression tests** | **`7 passed, 0 failed`** | Reproduces `@neon/auth` opaque cache bug and verifies `X-Force-Fetch` JWT retrieval, `/token` fallback, and fail-closed blocked-cookie behavior (`tests/test_frontend_auth_token.mjs`). |
| **Frontend plan warning tests** | **`3 passed, 0 failed`** | Verifies `getPlanWarnings()` handling of excluded AI recommendation warnings (`tests/test_frontend_plan_warnings.mjs`). |
| **Frontend ESLint (`eslint src`)** | **`0 errors, 2 warnings`** | Benign `react-refresh/only-export-components` warnings in `AuthContext.tsx` and `ThemeContext.tsx`. |
| **TypeScript (`tsc --noEmit`)** | **PASS (exit `0`)** | Zero type errors. |
| **Frontend builds (`build`, `build:neon`)** | **PASS (exit `0`)** | Non-blocking Vite chunk-size (`>500 kB`) and `zod` comment warnings. |
| **npm audit (prod & full)** | **`0 vulnerabilities`** | Both exit `0`. |
| **Python OSV audit** | **`0 / 62` locked packages vulnerable** | Checked against `api.osv.dev` (`0 / 64` dists including `pip`/`setuptools`). |

### Cloud Verification Status

- **Production (`data-forge-phi-six.vercel.app` + `data-forge-h7eg.onrender.com`):** Health check, authentication (`GET /api/v1/datasets → 200`), CSV upload (`POST /api/v1/upload`), Neon S3 persistence, Groq AI analysis, and cleaning plan generation are verified. **Full end-to-end production workflow verification (preview → approve → execute → validation → download → rollback) is pending deployment of these release-preparation fixes.**
- **Local Neon integration (pre-release):** Verified full 12-stage synthetic ecommerce workflow against live Neon PostgreSQL, Neon S3, and Groq AI (`openai/gpt-oss-120b`), with complete cleanup verified (`0` leftover DB rows/S3 objects). Auth dependency was overridden in-process to a synthetic test user ID for the automated script.

---

## Deployment Architecture & Known Limitations

Data Forge runs on free-tier infrastructure targeting `$0/month` recurring hosting cost:

- **Render Free Web Service:** Spins down after 15 minutes of inactivity (~30–60s cold start). The frontend retries only idempotent `GET`/`HEAD` requests (never non-idempotent `POST`/`DELETE`).
- **Neon PostgreSQL Free:** Scales to zero after 5 minutes idle; `pool_pre_ping=True`, `pool_recycle=300`, and bounded startup retries absorb wake-up latency.
- **Neon Object Storage (Beta Preview):** Private S3-compatible bucket (`5 GB` free tier sharing project egress). Portable via `STORAGE_MODE=s3` env vars.
- **Neon Shared SMTP:** Supports numeric OTP verification codes; clickable verification links require custom SMTP.
- **Groq Free Tier:** `openai/gpt-oss-120b` (`100 RPD` / `8,000 TPM`), protected by durable daily caps in `quota_usage`.
- **Single-region & portfolio scale:** Designed for low-traffic portfolio usage rather than high-concurrency enterprise workloads.
- **UI screenshots:** Not yet committed; only landing-page illustration assets exist under `frontend/public/landing/`.

---

## Additional Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — System design, 8-table database schema, security controls, and validation engine
- [docs/API_DESIGN.md](docs/API_DESIGN.md) — Complete REST endpoint registry, auth headers, rate limits, and status codes
- [docs/WORKFLOW.md](docs/WORKFLOW.md) — 10-stage data-cleaning lifecycle
- [DEPLOYMENT.md](DEPLOYMENT.md) — Cloud deployment architecture, env variable matrix, and free-tier operating notes
- [docs/ROLLBACK_PLAN.md](docs/ROLLBACK_PLAN.md) — Preserved Supabase ↔ Neon cutover & rollback procedure
