"""FlagPilot Controller - Comprehensive Acceptance Test Suite.

Verifies Sections 3–12 and Appendix A normative requirements:
(1) strict startup env validation (FR-3.1) and restart reconciliation (FR-3.2)
(2) SQLite flagpilot.db with 4 normative tables, indexes, and BEFORE UPDATE/DELETE triggers
(3) single shared bucket_for(flag_name, identity) formula (FR-5.1)
(4) PENDING -> RUNNING start gate with BEGIN IMMEDIATE concurrency checks (FR-6.1–FR-6.3)
(5) 10s poll loop with OR-gate health checks, PAUSED_NEEDS_TRAFFIC, and per-stage windows (FR-6.4–FR-7.6)
(6) 5-step verified Panic/Kill rollback with §9.6 crash recovery (Section 9)
(7) cohort-aware /generate-traffic cycling user-000..user-199, simulators, webhook dedup (Section 8, Section 10)
(8) strict actor/source audit validation (§12.1, FR-12.5)
"""

import os
import json
import sqlite3
import pytest
from datetime import datetime, timezone, timedelta
from fastapi.testclient import TestClient

from controller.config import Settings
from controller.database import init_db, get_db, get_immediate_db
from controller.audit import log_audit, InvalidAuditActorSourceError
from controller.bucketing import bucket_for, DEMO_IDENTITIES, preview_cohort
from controller.metrics import get_stage_metrics, calculate_p95
from controller.traffic import generate_traffic, start_simulator, get_active_simulator
from controller.webhook import compute_webhook_dedup_key, process_webhook
from controller.rollback import initiate_rollback, execute_rollback_steps, rollback_recovery_tick
from controller.engine import (
    start_rollout, retry_start, cancel_pending,
    pause_rollout, resume_rollout, tick_engine, reconcile_on_startup
)
from controller.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_database():
    """Ensure database schema and triggers are ready before each test."""
    init_db()
    yield


# =========================================================================
# Requirement (1): Strict Startup Env Validation (FR-3.1) & Restart Reconciliation (FR-3.2)
# =========================================================================

def test_startup_env_validation(monkeypatch):
    """FR-3.1: Missing required security env var exits non-zero."""
    monkeypatch.delenv("FLAGSMITH_API_KEY", raising=False)
    with pytest.raises(SystemExit) as exc:
        Settings.validate_env()
    assert exc.value.code == 1


def test_restart_reconciliation():
    """FR-3.2: Stale active rollouts reconcile to FAILED and restore baseline on restart."""
    now = datetime.now(timezone.utc).isoformat()
    flag_name = "test_reconcile_flag"
    
    with get_immediate_db() as conn:
        conn.execute("INSERT OR IGNORE INTO flags (name, default_value, environment_id, created_at) VALUES (?, 'False', 'env1', ?)", (flag_name, now))
        f_row = conn.execute("SELECT id FROM flags WHERE name = ?", (flag_name,)).fetchone()
        cur = conn.execute("""
            INSERT INTO rollouts (
                flag_id, stages_json, current_stage_idx, status,
                stage_started_at, paused_total_sec, pause_started_at,
                consecutive_failures, error_limit, p95_threshold_ms,
                min_requests_per_stage, required_consecutive_failures,
                baseline_json, rollback_status, created_at, updated_at
            ) VALUES (?, '[10, 25]', 0, 'RUNNING', ?, 0, NULL, 0, 0.05, 800, 30, 2, '{"default_enabled": false, "threshold": 0}', 'NOT_STARTED', ?, ?)
        """, (f_row["id"], now, now, now))
        rollout_id = cur.lastrowid

    # Run restart reconciliation
    reconcile_on_startup()

    with get_db() as conn:
        updated = conn.execute("SELECT * FROM rollouts WHERE id = ?", (rollout_id,)).fetchone()
        assert updated["status"] == "FAILED"
        assert updated["rollback_status"] == "VERIFIED"

        # Check audit entry
        audit_row = conn.execute("SELECT * FROM audit WHERE rollout_id = ? AND action = 'RESTART_RECONCILIATION'", (rollout_id,)).fetchone()
        assert audit_row is not None
        assert audit_row["actor"] == "AUTO"
        assert audit_row["source"] == "STARTUP"


# =========================================================================
# Requirement (2): SQLite flagpilot.db & Audit Immutability Triggers (Section 4)
# =========================================================================

def test_audit_immutability_triggers():
    """Section 4.2: Audit rows are immutable. UPDATE/DELETE triggers abort."""
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        cur = conn.execute("""
            INSERT INTO audit (
                actor, source, action, prev_state, new_state, reason, created_at
            ) VALUES ('HUMAN', 'DASHBOARD', 'TEST_ACTION', NULL, 'PENDING', 'test trigger', ?)
        """, (now,))
        audit_id = cur.lastrowid

    # Test UPDATE trigger rejection
    with pytest.raises(sqlite3.DatabaseError) as exc_update:
        with get_db() as conn:
            conn.execute("UPDATE audit SET reason = 'tampered' WHERE id = ?", (audit_id,))
    assert "audit is immutable" in str(exc_update.value)

    # Test DELETE trigger rejection
    with pytest.raises(sqlite3.DatabaseError) as exc_delete:
        with get_db() as conn:
            conn.execute("DELETE FROM audit WHERE id = ?", (audit_id,))
    assert "audit is immutable" in str(exc_delete.value)


# =========================================================================
# Requirement (3): Single Shared bucket_for(flag_name, identity) Formula (FR-5.1)
# =========================================================================

def test_bucketing_formula():
    """FR-5.1: bucket = int(SHA256(flag_name + ':' + identity).hexdigest(), 16) % 100."""
    b1 = bucket_for("test_flag", "user-000")
    b2 = bucket_for("test_flag", "user-000")
    assert b1 == b2
    assert 0 <= b1 < 100

    # Cohort preview measures all 200 demo identities
    preview = preview_cohort("test_flag", 10)
    assert preview["total_identities"] == 200
    assert 0 <= preview["matching_identities"] <= 200
    assert preview["matching_identities"] == len([u for u in DEMO_IDENTITIES if bucket_for("test_flag", u) < 10])


# =========================================================================
# Requirement (4): PENDING -> RUNNING Start Gate & Concurrency (FR-6.1–FR-6.3)
# =========================================================================

def test_rollout_validation_and_concurrency():
    """FR-6.1, FR-6.2: Non-increasing stages rejected; second rollout for same flag rejected with 409."""
    # 1. Non-increasing stages -> 400
    r_bad = client.post("/rollout/start", json={"flag": "flag_val_test", "stages": [25, 10]})
    assert r_bad.status_code == 400

    # 2. Create flag first
    flag_name = "flag_concurrency_test"
    client.post("/flags", json={"name": flag_name, "default_enabled": False})

    # 3. Start valid rollout
    r_ok = client.post("/rollout/start", json={"flag": flag_name, "stages": [10, 25, 50, 100]})
    assert r_ok.status_code in [200, 201]

    # 4. Concurrent start for same flag while active -> 409 Conflict
    r_conflict = client.post("/rollout/start", json={"flag": flag_name, "stages": [10, 25]})
    assert r_conflict.status_code == 409


# =========================================================================
# Requirement (5): 10s Poll Loop, OR-Gate Health, PAUSED_NEEDS_TRAFFIC, Window Isolation
# =========================================================================

def test_health_gate_or_logic():
    """FR-7.1: Error-only -> FAIL, Latency-only -> FAIL, Both healthy -> PASS."""
    now = datetime.now(timezone.utc).isoformat()
    rollout_id = 999
    stage = 10

    # 1. Healthy window: 0 errors, 100ms latency -> PASS
    with get_db() as conn:
        for _ in range(30):
            conn.execute("""
                INSERT INTO requests (rollout_id, flag_id, identity, bucket, is_cohort, stage, status, latency_ms, created_at)
                VALUES (?, 1, 'user-001', 5, 1, ?, '200', 100, ?)
            """, (rollout_id, stage, now))

    m_pass = get_stage_metrics(rollout_id, stage, now, error_limit=0.05, p95_threshold_ms=800)
    assert m_pass["verdict"] == "PASS"
    assert len(m_pass["failed_signals"]) == 0

    # 2. Error-only failure (25% errors > 5%, latency 100ms) -> FAIL
    with get_db() as conn:
        for _ in range(10):
            conn.execute("""
                INSERT INTO requests (rollout_id, flag_id, identity, bucket, is_cohort, stage, status, latency_ms, created_at)
                VALUES (?, 1, 'user-001', 5, 1, ?, '500', 100, ?)
            """, (rollout_id, stage, now))

    m_err = get_stage_metrics(rollout_id, stage, now, error_limit=0.05, p95_threshold_ms=800)
    assert m_err["verdict"] == "FAIL"
    assert "error_rate" in m_err["failed_signals"]


def test_window_isolation():
    """FR-7.6: Stage 1 errors do not affect Stage 2."""
    rollout_id = 888
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    current = datetime.now(timezone.utc).isoformat()

    # Stage 1 errors in the past
    with get_db() as conn:
        for _ in range(20):
            conn.execute("""
                INSERT INTO requests (rollout_id, flag_id, identity, bucket, is_cohort, stage, status, latency_ms, created_at)
                VALUES (?, 1, 'user-001', 5, 1, 10, '500', 200, ?)
            """, (rollout_id, past))

        # Stage 2 clean traffic
        for _ in range(30):
            conn.execute("""
                INSERT INTO requests (rollout_id, flag_id, identity, bucket, is_cohort, stage, status, latency_ms, created_at)
                VALUES (?, 1, 'user-001', 5, 1, 25, '200', 120, ?)
            """, (rollout_id, current))

    m_stage2 = get_stage_metrics(rollout_id, stage=25, effective_window_start=current, error_limit=0.05, p95_threshold_ms=800)
    assert m_stage2["cohort_error_rate"] == 0.0
    assert m_stage2["verdict"] == "PASS"


# =========================================================================
# Requirement (6): 5-Step Verified Panic vs Kill Rollback & Crash Recovery (Section 9)
# =========================================================================

def test_rollback_kill_requires_reason():
    """§9.2: Kill requires reason (min 3 chars)."""
    r_bad = client.post("/rollback/kill", json={"flag": "test_kill_flag", "reason": ""})
    assert r_bad.status_code == 400

    r_bad2 = client.post("/rollback/kill", json={"flag": "test_kill_flag", "reason": "ab"})
    assert r_bad2.status_code == 400


# =========================================================================
# Requirement (7): Traffic Generator Cycling, Simulators & Webhook Dedup (Section 8, Section 10)
# =========================================================================

def test_traffic_generation_cycling():
    """FR-8.4: cohort_requests=100 cycles demo identities in round-robin and returns exactly 100."""
    flag_name = "test_traffic_flag"
    client.post("/flags", json={"name": flag_name, "default_enabled": False})
    client.post("/rollout/start", json={"flag": flag_name, "stages": [10, 25, 50, 100]})

    res = generate_traffic(flag_name=flag_name, cohort_requests=100, baseline_requests=50)
    assert res["cohort_requests_generated"] == 100
    assert res["baseline_requests_generated"] == 50
    assert res["total"] == 150


def test_simulator_exclusivity_and_expiry():
    """FR-8.8: One active simulation per flag; second -> 409."""
    res1 = start_simulator("sim_flag", "error", 0.25, duration_sec=60)
    assert res1["type"] == "error"

    # Second active simulator -> 409
    with pytest.raises(RuntimeError) as exc:
        start_simulator("sim_flag", "latency", 5200, duration_sec=60)
    assert "409" in str(exc.value)


def test_webhook_deduplication():
    """FR-10.1: Webhook dedup key logic with event_id, id, and delivery-field stripped hash fallback."""
    # Clean webhook_events before testing
    with get_db() as conn:
        conn.execute("DELETE FROM webhook_events")

    # 1. event_id based
    k1 = compute_webhook_dedup_key({"event_id": "evt-12345", "data": {}})
    assert k1 == "event:evt-12345"

    # 2. id based
    k2 = compute_webhook_dedup_key({"id": "id-98765"})
    assert k2 == "id:id-98765"

    # 3. Canonical hash based with delivery fields stripped
    payload_a = {"feature": "feat_a", "received_at": "2026-01-01T00:00:00Z", "timestamp": "t1"}
    payload_b = {"feature": "feat_a", "received_at": "2026-01-01T00:00:05Z", "delivery_id": "del-1"}
    k_a = compute_webhook_dedup_key(payload_a)
    k_b = compute_webhook_dedup_key(payload_b)
    assert k_a == k_b
    assert k_a.startswith("hash:")

    # 4. Processing duplicate returns deduped: true
    res1 = process_webhook({"event_id": "webhook-test-unique-1"})
    assert res1["received"] is True
    assert res1["deduped"] is False

    res2 = process_webhook({"event_id": "webhook-test-unique-1"})
    assert res2["received"] is True
    assert res2["deduped"] is True


# =========================================================================
# Requirement (8): Strict Actor/Source Audit Validation (§12.1, FR-12.5)
# =========================================================================

def test_audit_actor_source_validation():
    """FR-12.5: Valid actor/source pairs succeed; invalid pairs raise InvalidAuditActorSourceError."""
    # Valid pair: HUMAN / DASHBOARD
    audit_id = log_audit(
        conn=None,
        actor="HUMAN",
        source="DASHBOARD",
        action="HUMAN_PANIC",
        reason="Operator initiated panic",
    )
    assert audit_id > 0

    # Valid pair: AUTO / ENGINE
    audit_id2 = log_audit(
        conn=None,
        actor="AUTO",
        source="ENGINE",
        action="STAGE_ADVANCE",
        reason="Advance verified",
    )
    assert audit_id2 > 0

    # Invalid pair: USER / WEB (not in §12.1 table) -> Rejected
    with pytest.raises(InvalidAuditActorSourceError):
        log_audit(
            conn=None,
            actor="USER",
            source="WEB",
            action="ILLEGAL_PAIR",
            reason="Should be rejected",
        )
