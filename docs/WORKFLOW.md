# Data Forge End-to-End Workflow

The Data Forge cleaning lifecycle follows a 10-stage workflow designed for transparency, safety, and reversibility:

```mermaid
flowchart LR
    S1["1. Upload"] --> S2["2. Profile"]
    S2 --> S3["3. AI Analyze"]
    S3 --> S4["4. Plan"]
    S4 --> S5["5. Simulate"]
    S5 --> S6["6. Approve"]
    S6 --> S7["7. Execute"]
    S7 --> S8["8. Validate"]
    S8 -->|"PASS / WARN"| S9["9. Commit vN"]
    S8 -->|"FAIL"| F["Abort Commit"]
    S9 --> S10["10. Download / Rollback"]
```

## Stage Details

1. **Upload (Secure Ingestion)**
   - Validates extension (`.csv`, `.xlsx`), `25 MB` max size, filename traversal safety, CSV null bytes, and bounded XLSX ZIP archive structure (`<= 500` entries, `<= 100 MB` uncompressed, `<= 100:1` compression ratio).
   - Stores the original file immutably under `datasets/{dataset_id}/...` in private Neon S3-compatible Object Storage (`STORAGE_MODE=s3`) or local disk (`STORAGE_MODE=local`), recording its SHA-256 digest and verified owner (`owner_id`).

2. **Profile (Observe)**
   - Deterministically computes row/column counts, missing-value ratios, uniqueness ratios, duplicate counts, and semantic pattern hints (emails, identifiers, dates, numeric types).

3. **AI Analyze (Reason)**
   - Sends only the compact statistical profile summary to Groq AI (`openai/gpt-oss-120b`) under prompt-injection defense rules.
   - Parses structured JSON output, clamps confidence scores, and filters recommendations against the 10-operation allow-list.

4. **Plan (Risk-Tagged Cleaning Plan)**
   - Converts AI recommendations into a validated `CleaningPlan` with per-operation risk classifications (`LOW`, `MEDIUM`, `HIGH`). Users may select a subset of transformations; changing selections invalidates prior approvals.

5. **Simulate (Dry Run & Loss Estimation)**
   - Executes the selected transformations on an **in-memory copy** of the dataset.
   - Computes per-operation impact stats, sample cell diffs, and the project-defined Information Loss Index (`0.0` to `1.0`). Original storage objects remain untouched.

6. **Approve (Human Gate)**
   - Blocks execution until the user explicitly approves the simulated plan via `POST /api/v1/plan/{plan_id}/approve`.

7. **Execute (Deterministic Engine)**
   - Applies approved operations using pre-compiled allow-listed Python functions (no `eval()` or `exec()`).

8. **Validate (Pre-Commit Safety Checks)**
   - Runs 5 deterministic checks (`SCHEMA_PRESERVATION`, `DATA_LOSS_CHECK`, `UNIQUENESS`, `FORMAT_CHECK`, `TRANSFORMATION_CONSISTENCY`).
   - A `FAIL` status aborts the version commit and preserves the active dataset version unchanged.

9. **Commit & Version (Immutable Parquet State Store)**
   - Serializes the cleaned DataFrame (safely handling mixed object columns) as Parquet to `datasets/{dataset_id}/versions/v{n}.parquet`.
   - Verifies dataset is not concurrently deleting under row lock (`.populate_existing()` + PostgreSQL `FOR UPDATE`), records SHA-256 digest and up to 100 cell-level `change_logs`, and updates `current_version`. If deletion begins mid-upload, rolls back and removes the newly uploaded object.

10. **Download, Rollback & Delete**
    - **Download:** Raw `v0` remains byte-for-byte immutable (UI displays a formula-safety warning before download); generated CSV exports (`v >= 1`) neutralize spreadsheet formula prefixes including column headers and leading whitespace.
    - **Rollback:** Verifies target Parquet SHA-256 hash integrity before moving `current_version` and writing a `rollback_events` entry.
    - **Clear History:** Removes audit logs and non-active intermediate versions while preserving `v0` and the active version.
    - **Delete Dataset:** Two-phase `status="deleting"` workflow removes S3 storage objects before metadata so partial failures remain safely retryable; blocks concurrent mutations with `HTTP 409`.
