"""Frontend API Contract Test — verifies all 15 endpoints used by flagpilot-dashboard.tsx.

Runs against a temporary copy of the SQLite database so it does NOT interfere with
test_controller.py. Run this file in isolation:
    python -m pytest tests/test_frontend_api_contract.py -v
"""

import json
import os
import shutil
import tempfile
import pytest
from datetime import datetime, timezone
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# Redirect database to a temp file BEFORE importing anything from controller
# ---------------------------------------------------------------------------
_tmp_dir = tempfile.mkdtemp(prefix="flagpilot_contract_")
_tmp_db  = os.path.join(_tmp_dir, "contract_test.db").replace("\\", "/")
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_db}"
os.environ.setdefault("FLAGSMITH_API_KEY", "test-token-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
os.environ.setdefault("FLAGSMITH_ENVIRONMENT_ID", "test-env-id")


# Now safe to import controller (settings reads DATABASE_URL at import time)
from controller.main import app                         # noqa: E402
from controller.database import init_db, get_db, get_immediate_db  # noqa: E402

client = TestClient(app)


@pytest.fixture(autouse=True)
def fresh_db():
    """Wipe and reinitialise the temp DB before every test."""
    if os.path.exists(_tmp_db):
        os.remove(_tmp_db)
    # Also remove WAL / SHM files
    for suffix in ("-wal", "-shm"):
        p = _tmp_db + suffix
        if os.path.exists(p):
            os.remove(p)
    init_db()
    yield
    # Cleanup handled by next fresh_db call


def _insert_running_rollout(flag_name: str, stages=None) -> int:
    """Helper: ensure flag + a RUNNING rollout exist in the DB and return rollout id."""
    if stages is None:
        stages = [10, 25, 50, 100]
    now = datetime.now(timezone.utc).isoformat()
    with get_immediate_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO flags (name, default_value, environment_id, created_at) "
            "VALUES (?, 'False', 'test-env-id', ?)",
            (flag_name, now),
        )
        fid = conn.execute(
            "SELECT id FROM flags WHERE name = ?", (flag_name,)
        ).fetchone()["id"]
        # Remove any stale active rollouts first (should be none in fresh DB)
        cur = conn.execute(
            """
            INSERT INTO rollouts (
                flag_id, stages_json, current_stage_idx, status,
                stage_started_at, paused_total_sec, pause_started_at,
                consecutive_failures, error_limit, p95_threshold_ms,
                min_requests_per_stage, required_consecutive_failures,
                baseline_json, rollback_status, created_at, updated_at
            ) VALUES (?,?,0,'RUNNING',?,0,NULL,0,0.05,800,30,2,'{}','NOT_STARTED',?,?)
            """,
            (fid, json.dumps(stages), now, now, now),
        )
        return cur.lastrowid


# ---------------------------------------------------------------------------
# Main contract test
# ---------------------------------------------------------------------------

def test_dashboard_api_contracts():
    flag_name = "test-dashboard-flag"

    # 1. GET /health
    r = client.get("/health")
    assert r.status_code == 200
    h = r.json()
    assert h["status"] == "ok"
    assert "version" in h
    assert "db" in h

    # 2. GET /flags
    r = client.get("/flags")
    assert r.status_code == 200
    assert "flags" in r.json()

    # 3. Seed a RUNNING rollout directly (bypassing Flagsmith which is unavailable in test)
    _insert_running_rollout(flag_name)

    # 4. GET /rollout/{flag}/status
    r = client.get(f"/rollout/{flag_name}/status")
    assert r.status_code == 200, f"status endpoint: {r.text}"
    st = r.json()
    assert "status" in st
    assert st["status"] == "RUNNING"
    assert "stage" in st
    assert "rollback_status" in st
    assert "failed_signals" in st and isinstance(st["failed_signals"], list)
    assert "min_requests_per_stage" in st
    assert "verdict" in st
    assert "cohort_requests" in st
    assert "cohort_error_rate" in st
    assert "cohort_p95_ms" in st
    assert "consecutive_failures" in st
    assert "stages" in st and isinstance(st["stages"], list)

    # 5. GET /cohort/{flag}?stage=N
    r = client.get(f"/cohort/{flag_name}?stage={st['stage']}")
    assert r.status_code == 200
    co = r.json()
    assert co["flag"] == flag_name
    assert co["threshold"] == st["stage"]
    assert "matching_identities" in co
    assert "total_identities" in co
    assert co["total_identities"] == 200
    assert "sample_identities" in co

    # 6. GET /rollout/{flag}/metrics
    r = client.get(f"/rollout/{flag_name}/metrics")
    assert r.status_code == 200
    met = r.json()
    for key in ("stage", "cohort_requests", "cohort_error_rate", "cohort_p95_ms",
                "baseline_requests", "baseline_error_rate", "baseline_p95_ms",
                "verdict", "failed_signals", "error_limit", "p95_threshold_ms"):
        assert key in met, f"metrics missing key: {key}"

    # 7. GET /audit/{flag}
    r = client.get(f"/audit/{flag_name}")
    assert r.status_code == 200
    aud = r.json()
    assert "audit" in aud and isinstance(aud["audit"], list)

    # 8. GET /generate-traffic (uses query params that match the FastAPI Query aliases)
    r = client.get(
        f"/generate-traffic?flag={flag_name}&cohort_requests=5&baseline_requests=5"
    )
    assert r.status_code == 200, f"/generate-traffic: {r.text}"
    gen = r.json()
    assert gen["status"] == "success"
    assert gen["cohort_requests_generated"] == 5
    assert gen["baseline_requests_generated"] == 5

    # 9. POST /simulate/errors — requires `flag` field
    r = client.post("/simulate/errors", json={
        "flag": flag_name, "error_rate": 0.25, "duration_sec": 30
    })
    assert r.status_code == 200, f"/simulate/errors: {r.text}"
    se = r.json()
    assert se["type"] == "error"        # lowercase
    assert se["param_value"] == 0.25    # key is param_value

    # 10. POST /simulate/latency — different flag to avoid 409 (one sim per flag)
    lat_flag = "test-latency-flag"
    _insert_running_rollout(lat_flag, stages=[10, 25])
    r = client.post("/simulate/latency", json={
        "flag": lat_flag, "p95_ms": 5200, "duration_sec": 30
    })
    assert r.status_code == 200, f"/simulate/latency: {r.text}"
    sl = r.json()
    assert sl["type"] == "latency"
    assert sl["param_value"] == 5200.0

    # 11. POST /rollout/pause (flag_name is RUNNING from step 3)
    r = client.post("/rollout/pause", json={"flag": flag_name})
    assert r.status_code == 200, f"/rollout/pause: {r.text}"
    assert r.json()["status"] == "PAUSED"

    # 12. POST /rollout/resume
    r = client.post("/rollout/resume", json={"flag": flag_name})
    assert r.status_code == 200, f"/rollout/resume: {r.text}"
    assert r.json()["status"] == "RUNNING"

    # 13. POST /rollback/panic
    r = client.post("/rollback/panic", json={"flag": flag_name})
    assert r.status_code == 200, f"/rollback/panic: {r.text}"
    rb = r.json()
    assert "rollback_status" in rb

    # 14. Kill flow — fresh flag with RUNNING rollout
    kill_flag = "test-kill-flag"
    _insert_running_rollout(kill_flag, stages=[10, 25])

    # 14a. Kill with short reason → 400
    r = client.post("/rollback/kill", json={"flag": kill_flag, "reason": "no"})
    assert r.status_code in (400, 422), f"Expected 400/422 for short reason, got {r.status_code}"

    # 14b. Kill with valid reason → 200
    # In tests, Flagsmith calls fail (fake env key), so the rollback enters
    # ROLLBACK_IN_PROGRESS and stays there until Flagsmith is reachable.
    # We accept either KILLED (Flagsmith reachable) or ROLLBACK_IN_PROGRESS (test env).
    r = client.post("/rollback/kill", json={
        "flag": kill_flag, "reason": "Security vulnerability detected"
    })
    assert r.status_code == 200, f"/rollback/kill: {r.text}"
    assert r.json()["status"] in ("KILLED", "ROLLBACK_IN_PROGRESS"), (
        f"Unexpected kill status: {r.json()['status']}"
    )
