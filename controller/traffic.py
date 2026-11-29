"""FlagPilot Controller - Traffic Generator & Simulators.

Implements Section 8:
- Cohort-aware traffic generation with identity round-robin cycling up to 10,000 capacity (FR-8.1–FR-8.6)
- Error and latency simulators with timestamp auto-expiry and exclusivity (FR-8.7–FR-8.9)
"""

import json
import random
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Tuple
from controller.database import get_db, get_immediate_db
from controller.bucketing import DEMO_IDENTITIES, bucket_for, is_identity_in_cohort
from controller.flagsmith_client import flagsmith_client
from controller.audit import log_audit

logger = logging.getLogger("flagpilot.traffic")


def get_active_simulator(flag_name: str) -> Optional[Dict[str, Any]]:
    """Check if there is an unexpired simulator active for the flag (FR-8.8)."""
    now_str = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        row = conn.execute("""
            SELECT * FROM simulators
            WHERE flag_name = ? AND active_until > ?
        """, (flag_name, now_str)).fetchone()
        if row:
            return dict(row)
        # Clean up expired simulators
        conn.execute("DELETE FROM simulators WHERE flag_name = ? AND active_until <= ?", (flag_name, now_str))
    return None


def start_simulator(flag_name: str, sim_type: str, param_value: float, duration_sec: int) -> Dict[str, Any]:
    """Start an error or latency simulator (FR-8.7–FR-8.9).
    
    One active simulation per flag at a time. Starting a second -> 409 Conflict.
    Auto-expires at active_until.
    """
    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.isoformat()
    active_until_dt = now_dt + timedelta(seconds=duration_sec)
    active_until_str = active_until_dt.isoformat()

    with get_immediate_db() as conn:
        # Check active simulator
        existing = conn.execute("""
            SELECT * FROM simulators
            WHERE flag_name = ? AND active_until > ?
        """, (flag_name, now_str)).fetchone()
        if existing:
            raise RuntimeError(f"A simulator is already active for flag '{flag_name}' until {existing['active_until']} (409)")

        conn.execute("""
            INSERT OR REPLACE INTO simulators (flag_name, sim_type, param_value, active_until, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (flag_name, sim_type, param_value, active_until_str, now_str))

        # Fetch flag_id if available
        flag_row = conn.execute("SELECT id FROM flags WHERE name = ?", (flag_name,)).fetchone()
        flag_id = flag_row["id"] if flag_row else None

        log_audit(
            conn=conn,
            flag_id=flag_id,
            actor="SYSTEM",
            source="SIMULATOR",
            action="SIMULATOR_STARTED",
            prev_state=None,
            new_state=f"{sim_type}:{param_value}",
            reason=f"Started {sim_type} simulator with value {param_value} for {duration_sec}s",
        )

    return {
        "flag": flag_name,
        "type": sim_type,
        "param_value": param_value,
        "active_until": active_until_str,
    }


def generate_traffic(
    flag_name: Optional[str] = None,
    cohort_requests: int = 40,
    baseline_requests: int = 40,
) -> Dict[str, Any]:
    """Generate cohort-aware traffic cycling demo identities in round-robin order (FR-8.1–FR-8.6).
    
    Capacity: up to 10,000 requests per call.
    Logs every request into the requests table.
    """
    if cohort_requests < 0 or baseline_requests < 0:
        raise ValueError("Request counts cannot be negative")
    if cohort_requests > 10000 or baseline_requests > 10000:
        raise ValueError("Requested count exceeds capacity of 10,000 per call (400)")

    with get_db() as conn:
        # Determine target rollout & flag
        if flag_name:
            rollout_row = conn.execute("""
                SELECT r.*, f.name as flag_name
                FROM rollouts r
                JOIN flags f ON r.flag_id = f.id
                WHERE f.name = ? AND r.status IN ('RUNNING', 'PAUSED_NEEDS_TRAFFIC')
                ORDER BY r.id DESC LIMIT 1
            """, (flag_name,)).fetchone()
        else:
            rollout_row = conn.execute("""
                SELECT r.*, f.name as flag_name
                FROM rollouts r
                JOIN flags f ON r.flag_id = f.id
                WHERE r.status IN ('RUNNING', 'PAUSED_NEEDS_TRAFFIC')
                ORDER BY r.id DESC LIMIT 1
            """, ()).fetchone()

    if not rollout_row:
        # If no active rollout, check if flag exists in Flagsmith/flags
        actual_flag = flag_name or "default-flag"
        threshold = flagsmith_client.get_current_threshold(actual_flag)
        rollout_id = 0
        flag_id = 0
        stage = threshold
    else:
        actual_flag = rollout_row["flag_name"]
        rollout_id = rollout_row["id"]
        flag_id = rollout_row["flag_id"]
        stages = json.loads(rollout_row["stages_json"])
        stage = stages[rollout_row["current_stage_idx"]]
        threshold = stage

    # Filter matching demo identities for cohort and baseline
    matching_cohort = [ident for ident in DEMO_IDENTITIES if bucket_for(actual_flag, ident) < threshold]
    matching_baseline = [ident for ident in DEMO_IDENTITIES if bucket_for(actual_flag, ident) >= threshold]

    if cohort_requests > 0 and not matching_cohort:
        raise KeyError("no_matching_identities (422)")

    # Check active simulator
    sim = get_active_simulator(actual_flag)
    error_rate = 0.0
    latency_override_p95: Optional[int] = None
    if sim:
        if sim["sim_type"] == "error":
            error_rate = float(sim["param_value"])
        elif sim["sim_type"] == "latency":
            latency_override_p95 = int(sim["param_value"])

    records_to_insert = []
    now_dt = datetime.now(timezone.utc)

    # 1. Generate cohort requests by cycling round-robin (FR-8.4)
    for i in range(cohort_requests):
        ident = matching_cohort[i % len(matching_cohort)]
        b_val = bucket_for(actual_flag, ident)
        # Apply error simulator only to cohort (FR-8.7)
        is_error = (random.random() < error_rate) if error_rate > 0 else False
        status_val = "500" if is_error else "200"

        # Latency distribution
        if latency_override_p95 and latency_override_p95 > 1000:
            # Latency simulator active
            latency_val = random.randint(int(latency_override_p95 * 0.9), int(latency_override_p95 * 1.1))
        else:
            latency_val = random.randint(50, 250)

        records_to_insert.append((
            rollout_id, flag_id, ident, b_val, 1, stage, status_val, latency_val, now_dt.isoformat()
        ))

    # 2. Generate baseline requests by cycling round-robin
    if matching_baseline:
        for i in range(baseline_requests):
            ident = matching_baseline[i % len(matching_baseline)]
            b_val = bucket_for(actual_flag, ident)
            # Baseline stays clean (FR-8.7)
            status_val = "200"
            latency_val = random.randint(50, 200)

            records_to_insert.append((
                rollout_id, flag_id, ident, b_val, 0, stage, status_val, latency_val, now_dt.isoformat()
            ))

    # Bulk insert into requests table (FR-8.5)
    with get_db() as conn:
        conn.executemany("""
            INSERT INTO requests (
                rollout_id, flag_id, identity, bucket, is_cohort, stage, status, latency_ms, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, records_to_insert)

        # Audit log for traffic generation (FR-12.1 table)
        log_audit(
            conn=conn,
            flag_id=flag_id if flag_id > 0 else None,
            rollout_id=rollout_id if rollout_id > 0 else None,
            actor="SYSTEM",
            source="TRAFFIC",
            action="TRAFFIC_GENERATED",
            prev_state=None,
            new_state=None,
            reason=f"Generated {cohort_requests} cohort and {baseline_requests} baseline requests at stage {stage}%",
            metrics_snapshot={"cohort_generated": cohort_requests, "baseline_generated": baseline_requests, "threshold": threshold},
        )

    return {
        "status": "success",
        "cohort_requests_generated": cohort_requests,
        "baseline_requests_generated": baseline_requests,
        "total": cohort_requests + baseline_requests,
        "stage": stage,
        "threshold": threshold,
    }
