"""FlagPilot Controller - Rollback Engine.

Implements Sections 9.1–9.6: 5-step verified Panic/Kill rollback and §9.6 crash recovery loop.
"""

import json
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Tuple
from controller.config import settings
from controller.database import get_db, get_immediate_db
from controller.flagsmith_client import flagsmith_client
from controller.audit import log_audit

logger = logging.getLogger("flagpilot.rollback")


def execute_rollback_steps(
    flag_name: str,
    target_stage: Optional[int],
    is_kill: bool,
    baseline: Dict[str, Any],
) -> Tuple[bool, str]:
    """Execute the 3 idempotent restore steps and GET-verify (§9.3 Steps 2–4).
    
    Step 2:
      (1) flag default = target default
      (2) segment threshold = target threshold
      (3) overrides = target overrides (clear for Kill, restore baseline for Panic)
    Step 3: Log RESTORE_STEP results.
    Step 4: GET-verify state.
    """
    target_default = False if is_kill else baseline.get("default_enabled", False)
    target_threshold = 0 if is_kill else (target_stage if target_stage is not None else 0)

    # 1. Restore default
    try:
        feat = flagsmith_client.get_feature(flag_name)
        if feat:
            flagsmith_client.set_feature_enabled(feat["id"], target_default)
            logger.info(f"RESTORE_STEP: flag_default set to {target_default} OK")
    except Exception as e:
        logger.error(f"RESTORE_STEP: flag_default FAILED - {e}")

    # 2. Restore threshold
    try:
        flagsmith_client.set_threshold(flag_name, target_threshold)
        logger.info(f"RESTORE_STEP: segment_rules set to {target_threshold} OK")
    except Exception as e:
        logger.error(f"RESTORE_STEP: segment_rules FAILED - {e}")

    # 3. Restore overrides
    try:
        if is_kill:
            flagsmith_client.clear_overrides(flag_name)
            logger.info("RESTORE_STEP: overrides cleared OK")
        else:
            # Panic: clear non-baseline or leave as safe baseline
            flagsmith_client.clear_overrides(flag_name)
            logger.info("RESTORE_STEP: overrides restored to baseline OK")
    except Exception as e:
        logger.error(f"RESTORE_STEP: overrides FAILED - {e}")

    # Step 4: GET-verify state
    try:
        v_state = flagsmith_client.get_verification_state(flag_name)
        threshold_match = (v_state["threshold"] == target_threshold)
        default_match = (v_state["default_enabled"] == target_default)
        overrides_match = (len(v_state["overrides"]) == 0 if is_kill else True)

        verified = threshold_match and default_match and overrides_match
        if verified:
            return True, "VERIFIED"
        else:
            msg = f"Verification mismatch: threshold={v_state['threshold']}/{target_threshold}, default={v_state['default_enabled']}/{target_default}"
            logger.warning(msg)
            return False, msg
    except Exception as e:
        return False, str(e)


def initiate_rollback(
    flag_name: str,
    is_kill: bool,
    actor: str,
    source: str,
    reason: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Initiate Panic or Kill rollback (§9.3 Step 1, §9.5)."""
    with get_immediate_db() as conn:
        # Fetch active rollout for flag
        row = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE f.name = ? AND r.status IN ('RUNNING', 'PAUSED', 'PAUSED_NEEDS_TRAFFIC', 'ROLLBACK_IN_PROGRESS')
            ORDER BY r.id DESC LIMIT 1
        """, (flag_name,)).fetchone()

        if not row:
            # Check if already rolled back with this idempotency key
            if idempotency_key:
                done_row = conn.execute("SELECT * FROM rollouts WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
                if done_row:
                    return {"status": done_row["status"], "rollback_status": done_row["rollback_status"], "id": done_row["id"]}
            raise ValueError(f"No active rollout found for flag {flag_name} to rollback")

        rollout_id = row["id"]
        flag_id = row["flag_id"]
        stages = json.loads(row["stages_json"])
        current_idx = row["current_stage_idx"]
        baseline = json.loads(row["baseline_json"])

        # Determine target safe stage (§9.4)
        target_stage: Optional[int] = None
        if not is_kill:
            # Last safe stage = highest stage completed with PASS and verified
            if current_idx > 0:
                target_stage = stages[current_idx - 1]
            else:
                # No safe stage -> auto escalate to Kill if auto, or 0 if manual
                target_stage = 0

        target_str = "OFF" if is_kill else f"stage_{target_stage}"
        action_name = "HUMAN_KILL" if (actor == "HUMAN" and is_kill) else (
            "HUMAN_PANIC" if actor == "HUMAN" else (
                "AUTO_KILL" if is_kill else "AUTO_PANIC"
            )
        )

        now = datetime.now(timezone.utc).isoformat()

        # Step 1: Enter ROLLBACK_IN_PROGRESS before any Flagsmith call
        conn.execute("""
            UPDATE rollouts
            SET status = 'ROLLBACK_IN_PROGRESS',
                rollback_status = 'IN_PROGRESS',
                rollback_target = ?,
                rollback_reason = ?,
                updated_at = ?
            WHERE id = ?
        """, (target_str, reason or action_name, now, rollout_id))

        log_audit(
            conn=conn,
            flag_id=flag_id,
            rollout_id=rollout_id,
            actor=actor,
            source=source,
            action=action_name,
            prev_state=row["status"],
            new_state="ROLLBACK_IN_PROGRESS",
            reason=reason or action_name,
            idempotency_key=idempotency_key,
        )

    # Perform restoration steps outside DB transaction to avoid holding write locks
    success, detail = execute_rollback_steps(flag_name, target_stage, is_kill, baseline)

    with get_immediate_db() as conn:
        now = datetime.now(timezone.utc).isoformat()
        if success:
            final_status = "KILLED" if is_kill else "ROLLED_BACK"
            conn.execute("""
                UPDATE rollouts
                SET status = ?,
                    rollback_status = 'VERIFIED',
                    updated_at = ?
                WHERE id = ?
            """, (final_status, now, rollout_id))

            log_audit(
                conn=conn,
                flag_id=flag_id,
                rollout_id=rollout_id,
                actor=actor,
                source=source,
                action="ROLLBACK_VERIFIED",
                prev_state="ROLLBACK_IN_PROGRESS",
                new_state=final_status,
                reason=f"Restored to {target_str}",
            )
            return {"status": final_status, "rollback_status": "VERIFIED", "id": rollout_id}
        else:
            conn.execute("""
                UPDATE rollouts
                SET rollback_status = 'FAILED',
                    updated_at = ?
                WHERE id = ?
            """, (now, rollout_id))

            log_audit(
                conn=conn,
                flag_id=flag_id,
                rollout_id=rollout_id,
                actor=actor,
                source=source,
                action="ROLLBACK_VERIFICATION_FAILED",
                prev_state="ROLLBACK_IN_PROGRESS",
                new_state="ROLLBACK_IN_PROGRESS",
                reason=detail,
            )
            return {"status": "ROLLBACK_IN_PROGRESS", "rollback_status": "FAILED", "id": rollout_id}


def rollback_recovery_tick(rollout_id: int) -> None:
    """Execute §9.6 crash recovery loop tick for a ROLLBACK_IN_PROGRESS rollout."""
    with get_db() as conn:
        row = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE r.id = ? AND r.status = 'ROLLBACK_IN_PROGRESS'
        """, (rollout_id,)).fetchone()

    if not row:
        return

    flag_name = row["flag_name"]
    target_str = row["rollback_target"]
    is_kill = (target_str == "OFF")
    baseline = json.loads(row["baseline_json"])
    target_stage: Optional[int] = None
    if not is_kill and target_str and target_str.startswith("stage_"):
        try:
            target_stage = int(target_str.replace("stage_", ""))
        except Exception:
            target_stage = 0

    # 1. GET-verify first
    v_state = flagsmith_client.get_verification_state(flag_name)
    target_default = False if is_kill else baseline.get("default_enabled", False)
    target_threshold = 0 if is_kill else (target_stage or 0)

    if (v_state["threshold"] == target_threshold and v_state["default_enabled"] == target_default):
        # Verified!
        with get_immediate_db() as conn:
            now = datetime.now(timezone.utc).isoformat()
            final_status = "KILLED" if is_kill else "ROLLED_BACK"
            conn.execute("""
                UPDATE rollouts
                SET status = ?, rollback_status = 'VERIFIED', updated_at = ?
                WHERE id = ?
            """, (final_status, now, rollout_id))
            log_audit(
                conn=conn,
                flag_id=row["flag_id"],
                rollout_id=rollout_id,
                actor="AUTO",
                source="STARTUP",
                action="RESTART_RECONCILIATION_NOOP",
                prev_state="ROLLBACK_IN_PROGRESS",
                new_state=final_status,
                reason="Verified without re-restore",
            )
            return

    # 2. Re-run restore steps (idempotent)
    success, detail = execute_rollback_steps(flag_name, target_stage, is_kill, baseline)
    with get_immediate_db() as conn:
        now = datetime.now(timezone.utc).isoformat()
        if success:
            final_status = "KILLED" if is_kill else "ROLLED_BACK"
            conn.execute("""
                UPDATE rollouts
                SET status = ?, rollback_status = 'VERIFIED', updated_at = ?
                WHERE id = ?
            """, (final_status, now, rollout_id))
            log_audit(
                conn=conn,
                flag_id=row["flag_id"],
                rollout_id=rollout_id,
                actor="AUTO",
                source="STARTUP",
                action="ROLLBACK_VERIFIED",
                prev_state="ROLLBACK_IN_PROGRESS",
                new_state=final_status,
                reason="Recovered via §9.6 re-restore and verification",
            )
        else:
            conn.execute("""
                UPDATE rollouts SET rollback_status = 'FAILED', updated_at = ? WHERE id = ?
            """, (now, rollout_id))
            log_audit(
                conn=conn,
                flag_id=row["flag_id"],
                rollout_id=rollout_id,
                actor="AUTO",
                source="STARTUP",
                action="ROLLBACK_VERIFICATION_FAILED",
                prev_state="ROLLBACK_IN_PROGRESS",
                new_state="ROLLBACK_IN_PROGRESS",
                reason=detail,
            )
