# System Map & Technical Architecture Reference

This reference documents the technical specifications, schemas, formulas, and integration contracts for FlagPilot v2.2.

---

## 1. System Components Architecture

```
+-------------------------------------------------------+
|              Next.js Dashboard (Port 3000)            |
|       components/flagpilot-dashboard.tsx              |
|   - 2-Second Polling (NFR-P1)                         |
|   - 3 Separate Cohort Displays (FR-5.6)               |
|   - Operations: Start, Pause, Resume, Panic, Kill     |
|   - Traffic Lab: Generator + Simulators               |
+--------------------------+----------------------------+
                           | HTTP / JSON
                           v
+-------------------------------------------------------+
|            FastAPI Controller (Port 8000)             |
|   - main.py (REST Endpoints & Lifespan)               |
|   - engine.py (10s Poll Loop, Start Gate, Dwell)      |
|   - rollback.py (5-Step Panic/Kill + Recovery)        |
|   - metrics.py (Stage Window Filter + OR-Gate)        |
|   - traffic.py (Round-Robin Cycling & Simulators)     |
|   - webhook.py (Canonical SHA-256 Dedup)              |
|   - audit.py (Section 12.1 Actor x Source Matrix)     |
|   - bucketing.py (Normative SHA-256 Formula)          |
|   - config.py (FR-3.1 Startup Env Validation)         |
+--------------+--------------------------+-------------+
               |                          |
               v                          v
+-------------------------------+   +-----------------------------+
|   SQLite DB (flagpilot.db)    |   |  Flagsmith SaaS API (v2)    |
|   - flags                     |   |  https://api.flagsmith.com  |
|   - rollouts                  |   |  - Feature Versioning       |
|   - requests                  |   |  - Segment Thresholds       |
|   - audit (Immutable Trigger) |   |  - Identity Overrides       |
+-------------------------------+   +-----------------------------+
```

---

## 2. SQLite Database Schema & Triggers (`flagpilot.db`)

### Normative Tables
1. **`flags`**:
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `name TEXT UNIQUE NOT NULL`
   - `default_value TEXT NOT NULL DEFAULT 'False'`
   - `environment_id TEXT NOT NULL`
   - `created_at TEXT NOT NULL`
2. **`rollouts`**:
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `flag_id INTEGER NOT NULL REFERENCES flags(id)`
   - `stages_json TEXT NOT NULL` (e.g. `"[10, 25, 50, 100]"`)
   - `current_stage_idx INTEGER NOT NULL DEFAULT 0`
   - `status TEXT NOT NULL` (`PENDING`, `RUNNING`, `PAUSED`, `PAUSED_NEEDS_TRAFFIC`, `ROLLBACK_IN_PROGRESS`, `ROLLED_BACK`, `COMPLETED`, `FAILED`, `KILLED`)
   - `stage_started_at TEXT NOT NULL`
   - `paused_total_sec REAL NOT NULL DEFAULT 0.0`
   - `pause_started_at TEXT`
   - `consecutive_failures INTEGER NOT NULL DEFAULT 0`
   - `error_limit REAL NOT NULL DEFAULT 0.05`
   - `p95_threshold_ms REAL NOT NULL DEFAULT 800.0`
   - `min_requests_per_stage INTEGER NOT NULL DEFAULT 30`
   - `required_consecutive_failures INTEGER NOT NULL DEFAULT 2`
   - `baseline_json TEXT NOT NULL`
   - `rollback_status TEXT NOT NULL DEFAULT 'NOT_STARTED'` (`NOT_STARTED`, `ROLLBACK_IN_PROGRESS`, `VERIFIED`)
   - `rollback_target TEXT`
   - `rollback_reason TEXT`
   - `created_at TEXT NOT NULL`
   - `updated_at TEXT NOT NULL`
3. **`requests`**:
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `rollout_id INTEGER NOT NULL REFERENCES rollouts(id)`
   - `flag_id INTEGER NOT NULL REFERENCES flags(id)`
   - `identity TEXT NOT NULL`
   - `bucket INTEGER NOT NULL`
   - `is_cohort INTEGER NOT NULL` (1 = cohort, 0 = baseline)
   - `stage INTEGER NOT NULL`
   - `status TEXT NOT NULL` (e.g. `'200'`, `'500'`)
   - `latency_ms REAL NOT NULL`
   - `created_at TEXT NOT NULL`
4. **`audit`**:
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `flag_id INTEGER REFERENCES flags(id)`
   - `rollout_id INTEGER REFERENCES rollouts(id)`
   - `actor TEXT NOT NULL`
   - `source TEXT NOT NULL`
   - `action TEXT NOT NULL`
   - `prev_state TEXT`
   - `new_state TEXT`
   - `reason TEXT`
   - `metrics_snapshot_json TEXT`
   - `idempotency_key TEXT`
   - `created_at TEXT NOT NULL`

### Immutability Triggers (FR-4.2)
```sql
CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit is immutable');
END;
```

---

## 3. Bucketing Formula (FR-5.1)
```python
def bucket_for(flag_name: str, identity: str) -> int:
    key = f"{flag_name}:{identity}".encode("utf-8")
    return int(hashlib.sha256(key).hexdigest(), 16) % 100
```
- Demo cohort consists of `user-000` through `user-199`.
- Identity belongs to cohort if `bucket < stage_threshold`.

---

## 4. Section 12.1 Actor $\times$ Source Matrix
| Actor | Allowed Sources |
| :--- | :--- |
| `HUMAN` | `CLI`, `DASHBOARD` |
| `AUTO` | `ENGINE`, `WEBHOOK`, `STARTUP` |
| `SYSTEM` | `CONTROLLER`, `TRAFFIC` |

---

## 5. Flagsmith SaaS v2 Feature Versioning Flow
Because `use_v2_feature_versioning: true` on environment `121521`:
1. **Set Threshold**:
   - `POST /api/v1/environments/{env_id}/features/{feature_id}/versions/`
   - Creates new draft version with updated segment override / rule.
   - `POST /api/v1/environments/{env_id}/features/{feature_id}/versions/{version_sha}/publish/`
2. **Clear Identity Overrides**:
   - `GET /api/v1/environments/{env_key}/identities/{identity_id}/featurestates/`
   - `DELETE /api/v1/environments/{env_key}/identities/{identity_id}/featurestates/{feature_state_id}/`
3. **Authentication**:
   - Personal Access Token requires `Authorization: Token <key>`.
   - Client calls require `X-Environment-Key: <server_key>`.
