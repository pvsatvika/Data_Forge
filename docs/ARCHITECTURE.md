# Data Forge System Architecture

Data Forge is an AI-assisted data profiling, cleaning, dry-run simulation, validation, versioning, and rollback platform built to keep transformations **transparent, deterministic, and reversible**.

---

## 1. Core Architectural Principle: LLM Decides — Code Executes

The AI engine (Groq API, default model `openai/gpt-oss-120b`) **never** directly modifies datasets, generates executable Python scripts, or accesses raw unbounded rows. It acts solely as a **declarative recommendation engine**:

1. FastAPI extracts a compact statistical profile (column types, null/unique ratios, duplicate counts, pattern hints).
2. Groq receives that summary under prompt-injection defense instructions and returns structured JSON recommendations.
3. Server-side validation rejects unknown operations, clamps confidence scores, and enforces parameter types before building a cleaning plan.
4. All actual data changes execute through **10 pre-compiled, allow-listed Python functions**—`eval()` and `exec()` are never used.

---

## 2. Production Architecture

```mermaid
flowchart TD
    Browser["User Browser"] -->|"HTTPS SPA"| Vercel["Vercel Hobby (React 18 + Vite 6 + TS)"]
    Browser -->|"Auth & OTP / EdDSA JWT"| NeonAuth["Neon Managed Better Auth"]
    Browser -->|"REST API + Bearer JWT"| Render["Render Free (FastAPI / Uvicorn)"]

    Render -->|"JWKS Verify (EdDSA)"| NeonAuth
    Render -->|"SQLAlchemy 2 + psycopg v3 (pooled)"| NeonDB["Neon PostgreSQL (public schema)"]
    Render -->|"Boto3 S3 (path-style SigV4)"| NeonS3["Neon Object Storage (private bucket)"]
    Render -->|"Compact Profile JSON"| Groq["Groq API (openai/gpt-oss-120b)"]

    Alembic["Alembic (manual DDL)"] -->|"DIRECT_DATABASE_URL"| NeonDB
```

For automated testing and offline development, the backend switches seamlessly via environment variables to **SQLite** and **local filesystem storage** (`STORAGE_MODE=local`).

---

## 3. Backend Module Breakdown

| Package | Responsibility |
| :--- | :--- |
| `app/config/` | `settings.py` — explicit `ENV_FILE` loading with `override=False` so platform env vars always win |
| `app/db/` | `models.py` (8 tables), `session.py` (pooled/direct engine factory, PgBouncer `prepare_threshold=None`, bounded wake-up retry) |
| `app/security/` | `auth.py` (strict fail-closed `EdDSA` JWKS JWT verification), `file_validation.py` (upload/ZIP/CSV guards), `quota.py` (atomic SQL daily quotas + `slowapi`) |
| `app/storage/` | `service.py` — portable `StorageService` supporting S3-compatible buckets (`boto3`) and local disk |
| `app/profiling/` | Deterministic CSV/XLSX loading and statistical profiling |
| `app/ai/` | Groq client, prompt builder, structured response validation, allow-list filtering |
| `app/planning/` | Validated `CleaningPlan` builder and risk classification (`LOW` / `MEDIUM` / `HIGH`) |
| `app/transformations/` | 10 allow-listed deterministic functions and strict parameter registry |
| `app/loss_estimation/` | In-memory dry-run simulator and Information Loss Index calculator |
| `app/validation/` | 5-check pre-commit validation suite |
| `app/versioning/` | Immutable Parquet serialization (mixed-type safe), concurrency-guarded commits, SHA-256 rollback |
| `app/api/routes/` | `/health` and authenticated dataset lifecycle routes under `/api/v1` |

---

## 4. Database Schema (`public` schema, Alembic-managed)

Managed via `backend/alembic/versions/0001_initial_schema.py` (never touches Neon's managed `neon_auth` schema):

| Table | Purpose | Key Design Notes |
| :--- | :--- | :--- |
| `datasets` | Dataset metadata, active version pointer, status, cached profile | `owner_id` (`NOT NULL`, indexed) stores verified JWT `sub`; `status` includes `"deleting"` marker |
| `analyses` | Stored Groq AI semantic analysis JSON and `model_used` | Scoped by `dataset_id` |
| `plans` | Draft / approved / rejected / executed cleaning plans & loss estimates | Stores `plan_json`, `preview_json`, `approved_at`, `executed_at` |
| `versions` | Immutable Parquet version metadata | Tracks `version_number`, `parent_version_id`, `file_path`, `sha256`, row/column counts |
| `change_logs` | Cell-level audit trail (capped at 100 entries per commit) | Tracks `row_identifier`, `column_name`, `old_value`, `new_value`, `operation` |
| `validations` | Pre-commit validation report (`PASS`, `WARN`, `FAIL`) | Linked to `plan_id` and committed `version_id` |
| `rollback_events` | Audit trail of version rollbacks | Records `from_version`, `to_version`, `timestamp`, `reason` |
| `quota_usage` | Durable daily UTC quota counters | Unique constraint on `(bucket_date, resource, scope_type, scope_key)`; IP stored as SHA-256 prefix |

---

## 5. Deterministic Transformation Registry

Allow-listed functions in `backend/app/transformations/registry.py`:
- `trim_whitespace`
- `lowercase`
- `uppercase`
- `normalize_email`
- `normalize_phone`
- `fill_missing` (`strategy`: `constant`, `mean`, `median`, `mode`; numeric type compatibility enforced for `constant`)
- `replace_values` (requires non-empty dictionary `mapping`)
- `convert_type` (`target_type`: `string`, `integer`, `float`, `boolean`, `date`)
- `normalize_dates` (ISO `YYYY-MM-DD`)
- `remove_duplicates`

---

## 6. Information Loss Index (Project-Defined Metric)

Computed by `backend/app/loss_estimation/calculator.py` during in-memory dry-run simulation:

$$\text{Loss Index} = \min\left(1.0,\; 0.50 \times \frac{\text{Rows Removed}}{\text{Original Rows}} + 0.35 \times \frac{\text{Values Nullified}}{\text{Total Cells}} + 0.15 \times \frac{\text{Cells Changed}}{\text{Total Cells}}\right)$$

---

## 7. Validation-Before-Commit Suite

Implemented in `backend/app/validation/engine.py`. If overall status is `FAIL`, the version commit is aborted and `datasets.current_version` stays unchanged:

1. `SCHEMA_PRESERVATION` — `FAIL` if any original column is missing.
2. `DATA_LOSS_CHECK` — `FAIL` if actual rows removed exceed `2×` the dry-run estimate and `> 5` rows.
3. `UNIQUENESS` — `WARN` if likely identifier columns still contain duplicates.
4. `FORMAT_CHECK` — `WARN` if likely email columns match the email regex at `< 50%`.
5. `TRANSFORMATION_CONSISTENCY` — `FAIL` if `trim_whitespace` leaves untrimmed values.

---

## 8. Immutable Versioning, Concurrency Safety & Rollback

- **Object layout:** Original uploads and versioned Parquet files live under `datasets/{dataset_id}/...` in private S3 storage (`STORAGE_MODE=s3`) or local disk (`STORAGE_MODE=local`).
- **Original immutability:** `v0` uploads are never overwritten; formula injection neutralization applies to generated CSV exports (`v >= 1`), with a frontend warning before downloading raw `v0` files.
- **SHA-256 rollback:** `perform_rollback()` downloads the target Parquet file, verifies its SHA-256 digest matches `versions.sha256`, updates `datasets.current_version`, and records a `rollback_events` row.
- **In-flight deletion race protection:** `DELETE /api/v1/datasets/{id}` commits `status="deleting"` before network S3 deletion (returning `503` for retry on storage failure) and acquires a PostgreSQL `FOR UPDATE` lock before deleting metadata. In-flight versioning/rollback paths call `_assert_dataset_active(..., for_update=...)` using SQLAlchemy **`.populate_existing()`** (preventing stale identity-map reads) before uploading and again before committing, rolling back DB rows and deleting newly uploaded objects if deletion began mid-flight.

---

## 9. Security & Reliability Controls

- **Fail-closed JWT auth:** Only `EdDSA` tokens signed by `NEON_JWKS_URL` with matching `iss`, `aud`, `exp`, `kid`, and non-empty `sub` are accepted; missing server configuration returns `HTTP 401`.
- **Cross-user isolation:** Every dataset route checks `owner_id == current_user.id` and returns `HTTP 404` for unauthorized or unowned IDs.
- **XLSX zip-bomb protection:** Rejects invalid magic bytes, corrupt/encrypted archives, traversal paths, `> 500` entries, `> 100 MB` uncompressed size, or `> 100:1` compression ratio before `openpyxl` parsing.
- **Durable quota enforcement:** Atomic conditional `UPDATE ... WHERE count < limit` prevents TOCTOU races across concurrent requests and survives Render restarts.
- **Idempotent client retries:** The frontend Axios client retries only safe `GET`/`HEAD` requests during cold starts—never `POST`/`DELETE` mutations.
