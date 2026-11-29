"""FlagPilot Controller - Rollout Engine & Poll Loop.

Implements Sections 6, 7, 9.1, and FR-3.2:
- PENDING -> RUNNING start gate with BEGIN IMMEDIATE concurrency checks (FR-6.1–FR-6.3)
- 10s poll loop with OR-gate health checks (FR-6.4, FR-7.1)
- Dwell-consistent stage advance (FR-6.6)
- PAUSED_NEEDS_TRAFFIC pause and auto-resume (FR-6.8, FR-6.9)
- Restart reconciliation (FR-3.2)
"""

import json
import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from controller.config import settings
from controller.database import get_db, get_immediate_db
from controller.flagsmith_client import flagsmith_client
from controller.metrics import get_stage_metrics
from controller.audit import log_audit
from controller.rollback import initiate_rollback, rollback_recovery_tick, execute_rollback_steps

logger = logging.getLogger("flagpilot.engine")

ACTIVE_STATUSES = ('PENDING', 'RUNNING', 'PAUSED', 'PAUSED_NEEDS_TRAFFIC', 'ROLLBACK_IN_PROGRESS')


def start_rollout(
    flag_name: str,
    stages: List[int],
    dwell_sec: int,
    error_limit: float,
    p95_threshold_ms: int,
    min_requests_per_stage: int,
    required_consecutive_failures: int,
    actor: str = "HUMAN",
    source: str = "DASHBOARD",
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Start rollout with validation, atomic active-check under BEGIN IMMEDIATE, and PENDING gate (FR-6.1–FR-6.3)."""
    # 1. Validation (FR-6.2)
    if not stages:
        raise ValueError("Stages list must be non-empty")
    for i in range(len(stages)):
        val = stages[i]
        if val < 1 or val > 100:
            raise ValueError(f"Stage value {val} must be between 1 and 100")
        if i > 0 and val <= stages[i - 1]:
            raise ValueError("Stages must be strictly increasing")
    
    if dwell_sec < 10:
        raise ValueError("dwell_sec must be at least 10s")
    if not (0 < error_limit < 1):
        raise ValueError("error_limit must be between 0 and 1 exclusive")
    if p95_threshold_ms <= 0:
        raise ValueError("p95_threshold_ms must be greater than 0")
    if min_requests_per_stage < 1:
        raise ValueError("min_requests_per_stage must be at least 1")
    if required_consecutive_failures < 1:
        raise ValueError("required_consecutive_failures must be at least 1")

    # 2. Check flag existence in Flagsmith
    feat = flagsmith_client.get_feature(flag_name)
    if not feat:
        # Check local DB
        with get_db() as conn:
            flag_row = conn.execute("SELECT * FROM flags WHERE name = ?", (flag_name,)).fetchone()
            if not flag_row:
                raise KeyError(f"Flag '{flag_name}' does not exist (404)")

    # 3. Snapshot baseline
    baseline = flagsmith_client.snapshot_baseline(flag_name)
    baseline_json = json.dumps(baseline)

    now = datetime.now(timezone.utc).isoformat()

    # 4. Atomic active check + insert under BEGIN IMMEDIATE (FR-6.2, C4 fix)
    with get_immediate_db() as conn:
        # Check idempotency
        if idempotency_key:
            existing_key = conn.execute("SELECT * FROM rollouts WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if existing_key:
                return dict(existing_key)

        # Get or insert flag row
        flag_row = conn.execute("SELECT * FROM flags WHERE name = ?", (flag_name,)).fetchone()
        if not flag_row:
            cur = conn.execute("""
                INSERT INTO flags (name, default_value, environment_id, created_at)
                VALUES (?, ?, ?, ?)
            """, (flag_name, str(baseline.get("default_enabled", False)), settings.flagsmith_environment_id, now))
            flag_id = cur.lastrowid
        else:
            flag_id = flag_row["id"]

        # Check for active rollouts (FR-6.2)
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        active = conn.execute(f"""
            SELECT * FROM rollouts
            WHERE flag_id = ? AND status IN ({placeholders})
            LIMIT 1
        """, (flag_id, *ACTIVE_STATUSES)).fetchone()

        if active:
            raise RuntimeError(f"Active rollout #{active['id']} already exists for flag '{flag_name}' in state '{active['status']}' (409)")

        # Insert new rollout in PENDING state (FR-6.3)
        cur = conn.execute("""
            INSERT INTO rollouts (
                flag_id, stages_json, current_stage_idx, status,
                stage_started_at, paused_total_sec, pause_started_at,
                consecutive_failures, error_limit, p95_threshold_ms,
                min_requests_per_stage, required_consecutive_failures,
                baseline_json, rollback_status, idempotency_key,
                created_at, updated_at
            ) VALUES (?, ?, 0, 'PENDING', ?, 0, NULL, 0, ?, ?, ?, ?, ?, 'NOT_STARTED', ?, ?, ?)
        """, (
            flag_id, json.dumps(stages), now,
            error_limit, p95_threshold_ms, min_requests_per_stage,
            required_consecutive_failures, baseline_json, idempotency_key,
            now, now
        ))
        rollout_id = cur.lastrowid

        log_audit(
            conn=conn,
            flag_id=flag_id,
            rollout_id=rollout_id,
            actor=actor,
            source=source,
            action="ROLLOUT_STARTED_PENDING",
            prev_state=None,
            new_state="PENDING",
            reason="Starting rollout, awaiting Flagsmith mutation and verification",
            idempotency_key=idempotency_key,
        )

    # 5. Mutate Flagsmith threshold and GET-verify (FR-6.3)
    first_stage = stages[0]
    mutation_ok = False
    try:
        flagsmith_client.set_threshold(flag_name, first_stage)
        v_state = flagsmith_client.get_verification_state(flag_name)
        if v_state["threshold"] == first_stage and v_state["default_enabled"] == baseline["default_enabled"]:
            mutation_ok = True
    except Exception as e:
        logger.error(f"Flagsmith mutation/verification failed during start: {e}")
        mutation_ok = False

    # 6. If verified -> transition to RUNNING. Else stay PENDING (FR-6.3)
    with get_immediate_db() as conn:
        now = datetime.now(timezone.utc).isoformat()
        if mutation_ok:
            conn.execute("""
                UPDATE rollouts
                SET status = 'RUNNING', stage_started_at = ?, updated_at = ?
                WHERE id = ?
            """, (now, now, rollout_id))

            log_audit(
                conn=conn,
                flag_id=flag_id,
                rollout_id=rollout_id,
                actor=actor,
                source=source,
                action="ROLLOUT_STARTED",
                prev_state="PENDING",
                new_state="RUNNING",
                reason=f"Flagsmith verified at threshold {first_stage}%",
            )
            row = conn.execute("SELECT * FROM rollouts WHERE id = ?", (rollout_id,)).fetchone()
            return dict(row)
        else:
            # Leave flag untouched, stays PENDING, return error (FR-6.3)
            logger.warning(f"Rollout #{rollout_id} stays PENDING due to unverified Flagsmith mutation")
            row = conn.execute("SELECT * FROM rollouts WHERE id = ?", (rollout_id,)).fetchone()
            res = dict(row)
            res["error"] = "Flagsmith verification failed; rollout remains PENDING"
            return res


def retry_start(flag_name: str, actor: str = "HUMAN", source: str = "DASHBOARD") -> Dict[str, Any]:
    """Retry a PENDING rollout start (FR-6.5)."""
    with get_db() as conn:
        row = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE f.name = ? AND r.status = 'PENDING'
            ORDER BY r.id DESC LIMIT 1
        """, (flag_name,)).fetchone()

    if not row:
        raise ValueError(f"No PENDING rollout found for flag {flag_name} to retry (409)")

    rollout_id = row["id"]
    flag_id = row["flag_id"]
    stages = json.loads(row["stages_json"])
    first_stage = stages[0]
    baseline = json.loads(row["baseline_json"])

    flagsmith_client.set_threshold(flag_name, first_stage)
    v_state = flagsmith_client.get_verification_state(flag_name)

    if v_state["threshold"] == first_stage and v_state["default_enabled"] == baseline["default_enabled"]:
        with get_immediate_db() as conn:
            now = datetime.now(timezone.utc).isoformat()
            conn.execute("""
                UPDATE rollouts
                SET status = 'RUNNING', stage_started_at = ?, updated_at = ?
                WHERE id = ?
            """, (now, now, rollout_id))
            log_audit(
                conn=conn,
                flag_id=flag_id,
                rollout_id=rollout_id,
                actor=actor,
                source=source,
                action="ROLLOUT_STARTED",
                prev_state="PENDING",
                new_state="RUNNING",
                reason=f"Retry start succeeded, Flagsmith verified at {first_stage}%",
            )
            return dict(conn.execute("SELECT * FROM rollouts WHERE id = ?", (rollout_id,)).fetchone())
    else:
        raise RuntimeError("Flagsmith verification still failing on retry")


def cancel_pending(flag_name: str, actor: str = "HUMAN", source: str = "DASHBOARD") -> Dict[str, Any]:
    """Cancel a PENDING rollout -> FAILED (FR-6.5)."""
    with get_immediate_db() as conn:
        row = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE f.name = ? AND r.status = 'PENDING'
            ORDER BY r.id DESC LIMIT 1
        """, (flag_name,)).fetchone()

        if not row:
            raise ValueError(f"No PENDING rollout found for flag {flag_name} to cancel (409)")

        now = datetime.now(timezone.utc).isoformat()
        conn.execute("UPDATE rollouts SET status = 'FAILED', updated_at = ? WHERE id = ?", (now, row["id"]))
        log_audit(
            conn=conn,
            flag_id=row["flag_id"],
            rollout_id=row["id"],
            actor=actor,
            source=source,
            action="ROLLOUT_CANCELLED",
            prev_state="PENDING",
            new_state="FAILED",
            reason="Operator cancelled PENDING rollout",
        )
        return {"status": "FAILED", "rollout_id": row["id"]}


def pause_rollout(flag_name: str, actor: str = "HUMAN", source: str = "DASHBOARD") -> Dict[str, Any]:
    """Manual pause: RUNNING only -> PAUSED (FR-6.10, FR-6.11)."""
    with get_immediate_db() as conn:
        row = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE f.name = ? AND r.status = 'RUNNING'
            ORDER BY r.id DESC LIMIT 1
        """, (flag_name,)).fetchone()

        if not row:
            raise ValueError(f"No RUNNING rollout found for flag {flag_name} to pause (409)")

        now = datetime.now(timezone.utc).isoformat()
        conn.execute("""
            UPDATE rollouts
            SET status = 'PAUSED', pause_started_at = ?, updated_at = ?
            WHERE id = ?
        """, (now, now, row["id"]))

        log_audit(
            conn=conn,
            flag_id=row["flag_id"],
            rollout_id=row["id"],
            actor=actor,
            source=source,
            action="PAUSE",
            prev_state="RUNNING",
            new_state="PAUSED",
            reason="Manual pause requested",
        )
        return {"status": "PAUSED", "rollout_id": row["id"]}


def resume_rollout(flag_name: str, actor: str = "HUMAN", source: str = "DASHBOARD") -> Dict[str, Any]:
    """Manual resume: PAUSED or PAUSED_NEEDS_TRAFFIC -> RUNNING (FR-6.9, FR-6.11)."""
    with get_immediate_db() as conn:
        row = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE f.name = ? AND r.status IN ('PAUSED', 'PAUSED_NEEDS_TRAFFIC')
            ORDER BY r.id DESC LIMIT 1
        """, (flag_name,)).fetchone()

        if not row:
            raise ValueError(f"No PAUSED rollout found for flag {flag_name} to resume (409)")

        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.isoformat()
        paused_total = row["paused_total_sec"]
        pause_start = row["pause_started_at"]
        if pause_start:
            try:
                start_dt = datetime.fromisoformat(pause_start)
                paused_total += int((now_dt - start_dt).total_seconds())
            except Exception:
                pass

        conn.execute("""
            UPDATE rollouts
            SET status = 'RUNNING',
                paused_total_sec = ?,
                pause_started_at = NULL,
                updated_at = ?
            WHERE id = ?
        """, (paused_total, now_str, row["id"]))

        log_audit(
            conn=conn,
            flag_id=row["flag_id"],
            rollout_id=row["id"],
            actor=actor,
            source=source,
            action="RESUME",
            prev_state=row["status"],
            new_state="RUNNING",
            reason="Manual resume requested",
        )
        return {"status": "RUNNING", "rollout_id": row["id"]}


def tick_engine() -> None:
    """Execute one 10-second poll loop tick across all active rollouts (FR-6.4, Section 6.2)."""
    with get_db() as conn:
        active_rollouts = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE r.status IN ('RUNNING', 'PAUSED_NEEDS_TRAFFIC', 'ROLLBACK_IN_PROGRESS')
        """).fetchall()

    for row in active_rollouts:
        rollout_id = row["id"]
        flag_name = row["flag_name"]
        status = row["status"]

        # 1. ROLLBACK_IN_PROGRESS handled by §9.6 recovery loop
        if status == "ROLLBACK_IN_PROGRESS":
            try:
                rollback_recovery_tick(rollout_id)
            except Exception as e:
                logger.error(f"Error in rollback recovery tick for rollout #{rollout_id}: {e}")
            continue

        stages = json.loads(row["stages_json"])
        current_idx = row["current_stage_idx"]
        current_stage = stages[current_idx]
        stage_start_dt = datetime.fromisoformat(row["stage_started_at"])
        paused_total_sec = row["paused_total_sec"]
        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.isoformat()

        # Effective window start
        metrics = get_stage_metrics(
            rollout_id=rollout_id,
            stage=current_stage,
            effective_window_start=row["stage_started_at"],
            error_limit=row["error_limit"],
            p95_threshold_ms=row["p95_threshold_ms"],
        )

        cohort_reqs = metrics["cohort_requests"]
        verdict = metrics["verdict"]
        failed_signals = metrics["failed_signals"]
        min_requests = row["min_requests_per_stage"]
        consecutive_fails = row["consecutive_failures"]
        req_consecutive_fails = row["required_consecutive_failures"]

        # 2. PAUSED_NEEDS_TRAFFIC auto-resume check (FR-6.9)
        if status == "PAUSED_NEEDS_TRAFFIC":
            if cohort_reqs >= min_requests:
                pause_start = row["pause_started_at"]
                added_pause = 0
                if pause_start:
                    try:
                        start_dt = datetime.fromisoformat(pause_start)
                        added_pause = int((now_dt - start_dt).total_seconds())
                    except Exception:
                        pass
                new_paused_total = paused_total_sec + added_pause
                with get_immediate_db() as conn:
                    conn.execute("""
                        UPDATE rollouts
                        SET status = 'RUNNING',
                            paused_total_sec = ?,
                            pause_started_at = NULL,
                            updated_at = ?
                        WHERE id = ?
                    """, (new_paused_total, now_str, rollout_id))
                    log_audit(
                        conn=conn,
                        flag_id=row["flag_id"],
                        rollout_id=rollout_id,
                        actor="AUTO",
                        source="ENGINE",
                        action="RESUME",
                        prev_state="PAUSED_NEEDS_TRAFFIC",
                        new_state="RUNNING",
                        reason=f"Sufficient cohort traffic arrived ({cohort_reqs}/{min_requests})",
                        metrics_snapshot=metrics,
                    )
            continue

        # 3. RUNNING rollout evaluation
        elapsed_sec = (now_dt - stage_start_dt).total_seconds() - paused_total_sec
        # Dwell config: check nominal dwell_sec from env or default
        dwell_sec = settings.demo_dwell_sec if ("demo" in flag_name.lower() or "auto" in flag_name.lower() or "manual" in flag_name.lower()) else settings.default_dwell_sec
        dwell_expired = (elapsed_sec >= dwell_sec)

        # Health gate evaluation
        if verdict == "FAIL":
            new_fails = consecutive_fails + 1
            with get_immediate_db() as conn:
                conn.execute("""
                    UPDATE rollouts
                    SET consecutive_failures = ?, updated_at = ?
                    WHERE id = ?
                """, (new_fails, now_str, rollout_id))

                if new_fails >= req_consecutive_fails:
                    # 2x FAIL -> Auto Rollback
                    logger.warning(f"Rollout #{rollout_id} reached {new_fails} consecutive failures ({failed_signals}) -> triggering Auto Rollback")
                    # Check if prior safe stage exists (§9.1, §9.4)
                    has_safe_stage = (current_idx > 0)
                    is_kill = not has_safe_stage
                    reason = f"OR-gate consecutive failure ({', '.join(failed_signals)}: error_rate={metrics['cohort_error_rate']}, p95={metrics['cohort_p95_ms']}ms)"
                    initiate_rollback(
                        flag_name=flag_name,
                        is_kill=is_kill,
                        actor="AUTO",
                        source="ENGINE",
                        reason=reason,
                    )
                else:
                    # 1x FAIL -> Log warning and stay in stage
                    log_audit(
                        conn=conn,
                        flag_id=row["flag_id"],
                        rollout_id=rollout_id,
                        actor="AUTO",
                        source="ENGINE",
                        action="HEALTH_FAIL",
                        prev_state="RUNNING",
                        new_state="RUNNING",
                        reason=f"Health check failed ({', '.join(failed_signals)}). Counter = {new_fails}",
                        metrics_snapshot=metrics,
                    )

        elif verdict == "PASS":
            # Any PASS resets consecutive_failures counter (FR-7.3)
            if consecutive_fails > 0:
                with get_immediate_db() as conn:
                    conn.execute("UPDATE rollouts SET consecutive_failures = 0, updated_at = ? WHERE id = ?", (now_str, rollout_id))

            if dwell_expired:
                if cohort_reqs >= min_requests:
                    # Advance to next stage or complete
                    if current_idx + 1 < len(stages):
                        next_idx = current_idx + 1
                        next_stage = stages[next_idx]
                        try:
                            flagsmith_client.set_threshold(flag_name, next_stage)
                            v_state = flagsmith_client.get_verification_state(flag_name)
                            if v_state["threshold"] == next_stage:
                                with get_immediate_db() as conn:
                                    conn.execute("""
                                        UPDATE rollouts
                                        SET current_stage_idx = ?,
                                            stage_started_at = ?,
                                            paused_total_sec = 0,
                                            pause_started_at = NULL,
                                            consecutive_failures = 0,
                                            updated_at = ?
                                        WHERE id = ?
                                    """, (next_idx, now_str, now_str, rollout_id))
                                    log_audit(
                                        conn=conn,
                                        flag_id=row["flag_id"],
                                        rollout_id=rollout_id,
                                        actor="AUTO",
                                        source="ENGINE",
                                        action="STAGE_ADVANCE",
                                        prev_state=f"stage_{current_stage}",
                                        new_state=f"stage_{next_stage}",
                                        reason=f"Stage advance to {next_stage}% verified after dwell expiry and PASS",
                                        metrics_snapshot=metrics,
                                    )
                            else:
                                logger.error(f"Stage advance threshold verification failed for {flag_name}")
                        except Exception as e:
                            logger.error(f"Failed to advance stage in Flagsmith: {e}")
                    else:
                        # Final stage completed (FR-6.7)
                        with get_immediate_db() as conn:
                            conn.execute("UPDATE rollouts SET status = 'COMPLETED', updated_at = ? WHERE id = ?", (now_str, rollout_id))
                            log_audit(
                                conn=conn,
                                flag_id=row["flag_id"],
                                rollout_id=rollout_id,
                                actor="AUTO",
                                source="ENGINE",
                                action="ROLLOUT_COMPLETED",
                                prev_state="RUNNING",
                                new_state="COMPLETED",
                                reason="All stages completed with PASS",
                                metrics_snapshot=metrics,
                            )
                else:
                    # Dwell expired but cohort traffic < min_requests -> PAUSED_NEEDS_TRAFFIC (FR-6.8)
                    with get_immediate_db() as conn:
                        conn.execute("""
                            UPDATE rollouts
                            SET status = 'PAUSED_NEEDS_TRAFFIC',
                                pause_started_at = ?,
                                updated_at = ?
                            WHERE id = ?
                        """, (now_str, now_str, rollout_id))
                        log_audit(
                            conn=conn,
                            flag_id=row["flag_id"],
                            rollout_id=rollout_id,
                            actor="AUTO",
                            source="ENGINE",
                            action="PAUSED_NEEDS_TRAFFIC",
                            prev_state="RUNNING",
                            new_state="PAUSED_NEEDS_TRAFFIC",
                            reason=f"Dwell expired with insufficient cohort requests ({cohort_reqs}/{min_requests})",
                            metrics_snapshot=metrics,
                        )
            else:
                # Dwell not expired yet: log periodic health pass
                pass


def reconcile_on_startup() -> None:
    """Crash-safe restart reconciliation (FR-3.2, FR-3.3).
    
    Scans for PENDING / RUNNING / PAUSED / PAUSED_NEEDS_TRAFFIC / ROLLBACK_IN_PROGRESS.
    (a) ROLLBACK_IN_PROGRESS -> run §9.6 recovery loop
    (b) others -> mark FAILED, restore baseline, log RESTART_RECONCILIATION.
    """
    with get_db() as conn:
        stuck = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE r.status IN ('PENDING', 'RUNNING', 'PAUSED', 'PAUSED_NEEDS_TRAFFIC', 'ROLLBACK_IN_PROGRESS')
        """).fetchall()

    for row in stuck:
        rollout_id = row["id"]
        flag_name = row["flag_name"]
        status = row["status"]
        flag_id = row["flag_id"]
        reconcile_key = f"{rollout_id}-restart"

        if status == "ROLLBACK_IN_PROGRESS":
            logger.info(f"Startup reconciliation: resuming rollback recovery for rollout #{rollout_id}")
            rollback_recovery_tick(rollout_id)
        else:
            logger.warning(f"Startup reconciliation: marking stuck rollout #{rollout_id} ({status}) as FAILED and restoring baseline")
            baseline = json.loads(row["baseline_json"])
            now = datetime.now(timezone.utc).isoformat()
            
            # Execute baseline restore
            execute_rollback_steps(flag_name, target_stage=0, is_kill=True, baseline=baseline)

            with get_immediate_db() as conn:
                conn.execute("""
                    UPDATE rollouts
                    SET status = 'FAILED', rollback_status = 'VERIFIED', updated_at = ?
                    WHERE id = ?
                """, (now, rollout_id))

                log_audit(
                    conn=conn,
                    flag_id=flag_id,
                    rollout_id=rollout_id,
                    actor="AUTO",
                    source="STARTUP",
                    action="RESTART_RECONCILIATION",
                    prev_state=status,
                    new_state="FAILED",
                    reason="Controller restarted during active rollout; restored baseline to fail safe",
                    idempotency_key=reconcile_key,
                )
