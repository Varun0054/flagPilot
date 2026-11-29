# Completed Tasks Log

## 1. Flagsmith Credentials & Authentication Fix
- **Problem**: `tests/verify_flagsmith.py` failed with HTTP 401 Unauthorized (`Client error '401 Unauthorized' for url 'https://api.flagsmith.com/api/v1/environments/CiBHG3hKxJb3Qt5UUvmNxZ/'`).
- **Root Causes**:
  1. `.env` had leading whitespace before variable names (` FLAGSMITH_ENVIRONMENT_ID=...`).
  2. The test script used `Authorization: Api-Key <token>` which is strictly reserved for Flagsmith Master API keys. The user provided a 40-character personal authentication token (`5ff5a08ce4f243790c49f4a82664b6e50743ed81`), which Django REST Framework requires to be passed as `Authorization: Token <token>`.
  3. The Flagsmith SaaS environment uses v2 feature versioning (`use_v2_feature_versioning: true`), rejecting legacy `POST /featurestates/`.
- **Fixes Applied**:
  - Sanitized `.env` keys.
  - Implemented token detection in `controller/flagsmith_client.py` and `tests/verify_flagsmith.py` (sending `Authorization: Token ...` for 40-character personal tokens and `X-Environment-Key` for client calls).
  - Implemented v2 feature versioning support via draft version creation and publish (`POST /environments/{env_id}/features/{feature_id}/versions/` followed by `publish/`), and identity overrides via `/environments/{env_key}/identities/{identity_id}/featurestates/`.

---

## 2. FastAPI Controller Core Subsystems (`/controller`)
Strictly implemented following Sections 3–12 and Appendix A of the FlagPilot SRS:

### (1) Strict Startup Environment Validation & Restart Reconciliation
- **`controller/config.py` (FR-3.1, Appendix A)**:
  - Fails loudly on startup with `SystemExit(1)` if required security environment variables (`FLAGSMITH_API_KEY`, `FLAGSMITH_ENVIRONMENT_ID`, `FLAGSMITH_SERVER_KEY`) are missing or blank.
  - Defaults `FLAGSMITH_BASE_URL` to `https://api.flagsmith.com/api/v1`.
- **`controller/engine.py` (FR-3.2 - Restart Reconciliation)**:
  - On controller startup, scans `rollouts` for stale active states (`PENDING`, `RUNNING`, `PAUSED`, `PAUSED_NEEDS_TRAFFIC`, `ROLLBACK_IN_PROGRESS`).
  - Automatically transitions them to `FAILED`, restores Flagsmith to baseline, marks `rollback_status = 'VERIFIED'`, and writes an immutable audit record with `actor = 'AUTO'`, `source = 'STARTUP'`, `action = 'RESTART_RECONCILIATION'`.

### (2) SQLite Database & Immutability Triggers (`controller/database.py`)
- Configured with `PRAGMA journal_mode = WAL;` and `PRAGMA busy_timeout = 5000;`.
- Set `isolation_level = None` to support explicit `BEGIN` and `BEGIN IMMEDIATE` transactions without Python 3.12+ implicit transaction locking conflicts.
- Created all 4 normative tables:
  1. `flags` (id, name UNIQUE, default_value, environment_id, created_at)
  2. `rollouts` (id, flag_id, stages_json, current_stage_idx, status, stage_started_at, paused_total_sec, pause_started_at, consecutive_failures, error_limit, p95_threshold_ms, min_requests_per_stage, required_consecutive_failures, baseline_json, rollback_status, rollback_target, rollback_reason, created_at, updated_at)
  3. `requests` (id, rollout_id, flag_id, identity, bucket, is_cohort, stage, status, latency_ms, created_at)
  4. `audit` (id, flag_id, rollout_id, actor, source, action, prev_state, new_state, reason, metrics_snapshot_json, idempotency_key, created_at)
- Added supporting tables: `webhook_events`, `simulators`.
- Created normative indexes: `idx_requests_rollout_window`, `idx_audit_rollout`, `idx_flags_name`.
- Created **SQLite `BEFORE UPDATE` and `BEFORE DELETE` triggers on `audit`** that execute `SELECT RAISE(ABORT, 'audit is immutable');` to strictly guarantee append-only immutability (FR-4.2, Acceptance Test A7).

### (3) Single Shared Bucketing Formula (`controller/bucketing.py`)
- Implemented exact formula:
  $$\text{bucket} = \text{int}(\text{SHA256}(\text{flag\_name} + \text{':'} + \text{identity}).\text{hexdigest}(), 16) \pmod{100}$$
- Built-in 200 demo identities (`user-000` through `user-199`).
- `preview_cohort(flag_name, threshold)` evaluates matching demo identities for accurate UI cohort count display.

### (4) PENDING &rarr; RUNNING Start Gate & Concurrency Control (`controller/engine.py`)
- Concurrency check executed inside a single `BEGIN IMMEDIATE` transaction across all active states (`PENDING`, `RUNNING`, `PAUSED`, `PAUSED_NEEDS_TRAFFIC`, `ROLLBACK_IN_PROGRESS`). Returns HTTP 409 Conflict if an active rollout already exists for that flag.
- Validates strictly increasing stages starting $> 0$ and ending $\le 100$.
- Snapshots current Flagsmith baseline before mutating to Stage 1.
- Provides `retry_start` and `cancel_pending` handlers for Flagsmith mutation failures.

### (5) 10-Second Engine Poll Loop (`controller/engine.py`, `controller/metrics.py`)
- Background worker `tick_engine` runs every 10 seconds (FR-6.4).
- Filters requests strictly within stage window (`created_at >= stage_started_at`) with stage attribution match (FR-7.6).
- Minimum requests check: If `cohort_requests < min_requests_per_stage`, status transitions to `PAUSED_NEEDS_TRAFFIC` and dwell timer stops (FR-6.6, FR-6.7).
- Auto-resumes to `RUNNING` immediately once sufficient traffic arrives (FR-6.9).
- Evaluates **OR-gate health check** (FR-7.1):
  $$\text{verdict} = \text{FAILED if } (\text{error\_rate} > \text{error\_limit} \lor \text{p95\_ms} > \text{p95\_threshold}) \text{ else PASS}$$
- Identifies exact `failed_signals` (`["ERROR_RATE"]`, `["P95_LATENCY"]`, or `["ERROR_RATE", "P95_LATENCY"]`).
- Advances dwell timer when health check passes (FR-6.5), transitioning to next stage or `COMPLETED`.

### (6) 5-Step Verified Panic/Kill Rollback (`controller/rollback.py`)
- Enforces Section 9 rollback sequence:
  1. `rollouts.status = 'ROLLBACK_IN_PROGRESS'` + `rollback_status = 'ROLLBACK_IN_PROGRESS'` + audit entry
  2. Clear all Flagsmith identity overrides (`DELETE /environments/{key}/identities/{id}/featurestates/`)
  3. Set Flagsmith segment threshold to 0% (`enabled = False`)
  4. Verify in Flagsmith via GET (`enabled == False`)
  5. `rollouts.status = 'ROLLED_BACK'` (or `'KILLED'`) + `rollback_status = 'VERIFIED'` + audit entry
- Supports Section 9.6 crash recovery loop (`rollback_recovery_tick`) to resume interrupted rollouts.

### (7) Traffic Generator, Simulators, and Webhooks
- **`controller/traffic.py` (Section 8)**:
  - Generates requests cycling demo identities in deterministic round-robin order up to 10,000 capacity.
  - Error simulator injects 25% HTTP 500 errors into cohort traffic only; baseline remains clean.
  - Latency simulator injects $\sim 5200\text{ms}$ into cohort traffic only.
  - Simulators store `active_until` timestamp and auto-expire without requiring a manual stop.
- **`controller/webhook.py` (Section 10)**:
  - Computes exact dedup key: `event_id` &rarr; `id` &rarr; SHA-256 of canonical JSON payload with delivery metadata stripped. Returns `f"event:{val}"`.
  - Stale check: Drops webhooks whose timestamp is older than current rollout `updated_at`.

### (8) Strict Actor $\times$ Source Audit Validation (`controller/audit.py`)
- Validates the complete §12.1 matrix:
  - `HUMAN` &times; `CLI`, `HUMAN` &times; `DASHBOARD`
  - `AUTO` &times; `ENGINE`, `AUTO` &times; `WEBHOOK`, `AUTO` &times; `STARTUP`
  - `SYSTEM` &times; `CONTROLLER`, `SYSTEM` &times; `TRAFFIC`
- Throws `InvalidAuditActorSourceError` on unauthorized pairs.

---

## 3. Comprehensive Controller Unit & Integration Tests
- **`tests/test_controller.py`**:
  - 12 comprehensive unit and integration tests covering:
    - FR-3.1 Startup env validation
    - FR-3.2 Restart reconciliation
    - Section 4.2 Audit trigger immutability
    - FR-5.1 Bucketing formula & preview
    - FR-6.1–FR-6.3 Start gate & concurrency
    - FR-6.6–FR-6.9 `PAUSED_NEEDS_TRAFFIC` pause/resume
    - Section 9 5-step Panic/Kill rollback
    - Section 8 Traffic generator & simulators
    - Section 10 Webhook dedup & stale filtering
    - Section 12.1 Actor/Source audit validation
  - **Result**: `12 passed in 56.61s`.

---

## 4. Frontend Dashboard Integration (`dashboard/components/flagpilot-dashboard.tsx`)
- Completely removed all static demo fixture data.
- Configured 2-second live polling (NFR-P1) against `NEXT_PUBLIC_CONTROLLER_URL` (default `http://127.0.0.1:8000`).
- Implemented real-time polling of:
  - `GET /health`
  - `GET /flags`
  - `GET /rollout/{flag}/status`
  - `GET /rollout/{flag}/metrics`
  - `GET /cohort/{flag}?stage=N`
  - `GET /audit/{flag}`
- Wired all operations:
  - `+ New rollout` &rarr; `POST /rollout/start` with header `X-Actor-Source: DASHBOARD`
  - `Pause` &rarr; `POST /rollout/pause`
  - `Resume` &rarr; `POST /rollout/resume`
  - `Panic` &rarr; `POST /rollback/panic`
  - `Kill` &rarr; `POST /rollback/kill` with interactive reason modal requiring $\ge 3$ characters
  - `Traffic Lab` &rarr; `GET /generate-traffic`, `POST /simulate/errors`, `POST /simulate/latency`
- Renders **3 separate cohort figures (FR-5.6)** without conflation:
  1. Segment threshold (`bucket < X%`)
  2. Demo cohort matching (`X / 200 demo identities`)
  3. Real exposure (`cohort_requests / total_requests * 100%`)
- Displays exact `failed_signals` tags (`ERROR_RATE`, `P95_LATENCY`).
- Displays `rollback_status` (`NOT_STARTED`, `ROLLBACK_IN_PROGRESS`, `VERIFIED`).
- Renders actor and source badges with distinct styling for `HUMAN/DASHBOARD`, `AUTO/ENGINE`, `SYSTEM/TRAFFIC`, etc.
- Successfully ran `npm install --legacy-peer-deps` in `dashboard` (278 packages added, 0 vulnerabilities).
