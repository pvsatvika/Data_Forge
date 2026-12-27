# Data Forge API Specification

Base URL (production): `https://data-forge-h7eg.onrender.com/api/v1`

Interactive Swagger UI: `https://data-forge-h7eg.onrender.com/docs`

---

## Authentication

All endpoints except `GET /health` require a valid Neon Managed Better Auth JWT:

```http
Authorization: Bearer <EdDSA_JWT>
```

- Verified strictly against `NEON_JWKS_URL` (`EdDSA` only) with required claims `exp`, `sub`, `iss`, `aud`, and header `kid`.
- Missing server auth configuration fails closed with `HTTP 401`.
- Every dataset-scoped route enforces `datasets.owner_id == jwt.sub` and returns `HTTP 404` for nonexistent, unowned, or other users' datasets.

---

## Complete Endpoint Registry

| Method | Endpoint (and alias) | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Public | Returns service status, name, version, and environment |
| `POST` | `/upload` (`/datasets/upload`) | Required | Upload CSV or XLSX dataset (`25 MB` max, bounded XLSX archive check) |
| `GET` | `/datasets` | Required | List datasets owned by the authenticated user |
| `GET` | `/datasets/{dataset_id}` | Required | Fetch metadata for an owned dataset (remains readable while `status="deleting"`) |
| `DELETE` | `/datasets/{dataset_id}` | Required | Permanently delete dataset, all related DB rows, and S3 storage objects (two-phase, retryable) |
| `GET` | `/profile/{dataset_id}` (`/datasets/{dataset_id}/profile`) | Required | Generate or retrieve deterministic statistical profile |
| `POST` | `/analyze/{dataset_id}` (`/datasets/{dataset_id}/analyze`) | Required | Run Groq AI semantic analysis (`openai/gpt-oss-120b`) |
| `GET` | `/analyze/{dataset_id}` (`/datasets/{dataset_id}/analyze`) | Required | Retrieve latest stored AI semantic analysis |
| `POST` | `/plan/{dataset_id}` (`/datasets/{dataset_id}/plan`) | Required | Construct validated, risk-tagged cleaning plan from AI analysis |
| `GET` | `/plan/{dataset_id}` (`/datasets/{dataset_id}/plan`) | Required | Retrieve latest cleaning plan |
| `POST` | `/preview/{dataset_id}` (`/datasets/{dataset_id}/preview`) | Required | Run in-memory dry-run simulation, cell diffs, and Information Loss Index |
| `POST` | `/plan/{plan_id}/approve` | Required | Explicit human approval gate unlocking execution |
| `POST` | `/plan/{plan_id}/reject` | Required | Reject a cleaning plan |
| `POST` | `/execute/{dataset_id}` (`/datasets/{dataset_id}/execute`) | Required | Execute approved plan deterministically, validate, and commit Parquet version |
| `GET` | `/validation/{dataset_id}` (`/datasets/{dataset_id}/validation`) | Required | Retrieve latest pre-commit validation report |
| `GET` | `/history/{dataset_id}` (`/datasets/{dataset_id}/history`) | Required | Retrieve immutable version history for owned dataset |
| `POST` | `/history/{dataset_id}/clear` (`/datasets/{dataset_id}/history/clear`, `DELETE /history/{dataset_id}`, `DELETE /datasets/{dataset_id}/history`) | Required | Clear change logs, rollback events, and non-active intermediate versions (preserves `v0` & active version) |
| `POST` | `/rollback/{dataset_id}` (`/datasets/{dataset_id}/rollback`) | Required | Roll back active version pointer after SHA-256 integrity verification |
| `GET` | `/download/{dataset_id}` (`/datasets/{dataset_id}/download`) | Required | Download active or `?version=N` dataset (`v0` original immutable; `v >= 1` CSV formula-neutralized) |

---

## Rate Limits & Durable Daily Quotas

In-memory burst caps (`slowapi`, per client IP) protect against short spikes, while atomic SQL counters in `quota_usage` persist UTC daily limits across restarts:

| Action | Burst Limit (`slowapi`) | Default User Daily Limit | Default IP Daily Limit | Default Global Daily Limit |
| :--- | :--- | :--- | :--- | :--- |
| Upload (`POST /upload`) | `10/minute` | `25` | `40` | `150` |
| AI Analysis (`POST /analyze/{id}`) | `8/minute` | `15` | `20` | `85` |
| Download (`GET /download/{id}`) | `30/minute` | `60` | `100` | `400` |

IP addresses are stored only as truncated SHA-256 hashes.

---

## Standard HTTP Status Semantics

| Status | Meaning |
| :--- | :--- |
| `200` / `201` | Request succeeded / resource created |
| `400` | Validation error (bad file type, corrupt/unsafe XLSX archive, invalid parameters/version) |
| `401` | Missing, malformed, expired, invalid-signature, or misconfigured JWT (fail closed) |
| `404` | Resource not found, unowned, or owned by another user |
| `409` | Conflict — dataset deletion is in progress (`status="deleting"`); mutation/processing blocked |
| `422` | Execution blocked (unapproved plan or automated validation suite returned `FAIL`) |
| `429` | Burst rate limit, durable daily quota, or upstream Groq rate limit exceeded |
| `503` | Database waking up/unavailable, quota exhausted, or retryable partial storage failure on delete |
