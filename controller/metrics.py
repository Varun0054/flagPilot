"""FlagPilot Controller - Metrics Calculation Layer.

Implements Sections 7.4, 7.5, and 12.4 normative per-stage metrics window and OR-gate verdict.
"""

import math
import sqlite3
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from controller.database import get_db

ERROR_STATUSES = {"500", "502", "503", "504", "timeout", "error"}


def calculate_p95(latencies: List[int]) -> int:
    """Calculate 95th percentile latency (nearest rank / standard percentiles)."""
    if not latencies:
        return 0
    latencies.sort()
    idx = math.ceil(0.95 * len(latencies)) - 1
    idx = max(0, min(idx, len(latencies) - 1))
    return latencies[idx]


def get_stage_metrics(
    rollout_id: int,
    stage: int,
    effective_window_start: str,
    error_limit: float = 0.05,
    p95_threshold_ms: int = 800,
    conn: Optional[sqlite3.Connection] = None,
) -> Dict[str, Any]:
    """Calculate cohort and baseline metrics for the current stage window (FR-7.6, FR-12.4).
    
    Cumulative metrics MUST NOT be used. Stage 1 errors MUST NOT poison Stage 2.
    """
    sql = """
    SELECT is_cohort, status, latency_ms
    FROM requests
    WHERE rollout_id = ? AND stage = ? AND created_at >= ?
    """
    params = (rollout_id, stage, effective_window_start)

    def process_rows(cursor: sqlite3.Cursor) -> Dict[str, Any]:
        cohort_requests = 0
        cohort_errors = 0
        cohort_latencies: List[int] = []

        baseline_requests = 0
        baseline_errors = 0
        baseline_latencies: List[int] = []

        for row in cursor.fetchall():
            is_cohort = bool(row["is_cohort"])
            status_str = str(row["status"]).lower()
            latency = int(row["latency_ms"])

            if is_cohort:
                cohort_requests += 1
                if status_str in ERROR_STATUSES:
                    cohort_errors += 1
                cohort_latencies.append(latency)
            else:
                baseline_requests += 1
                if status_str in ERROR_STATUSES:
                    baseline_errors += 1
                baseline_latencies.append(latency)

        cohort_error_rate = (cohort_errors / cohort_requests) if cohort_requests > 0 else 0.0
        cohort_p95_ms = calculate_p95(cohort_latencies)

        baseline_error_rate = (baseline_errors / baseline_requests) if baseline_requests > 0 else 0.0
        baseline_p95_ms = calculate_p95(baseline_latencies)

        # Health OR-Gate computation (Section 7.1)
        failed_signals: List[str] = []
        if cohort_requests == 0:
            verdict = "INSUFFICIENT_DATA"
        else:
            error_failed = (cohort_error_rate > error_limit)
            latency_failed = (cohort_p95_ms > p95_threshold_ms)

            if error_failed:
                failed_signals.append("error_rate")
            if latency_failed:
                failed_signals.append("p95")

            verdict = "FAIL" if (error_failed or latency_failed) else "PASS"

        return {
            "stage": stage,
            "window_start": effective_window_start,
            "cohort_requests": cohort_requests,
            "cohort_error_rate": round(cohort_error_rate, 4),
            "cohort_p95_ms": cohort_p95_ms,
            "baseline_requests": baseline_requests,
            "baseline_error_rate": round(baseline_error_rate, 4),
            "baseline_p95_ms": baseline_p95_ms,
            "verdict": verdict,
            "failed_signals": failed_signals,
            "error_limit": error_limit,
            "p95_threshold_ms": p95_threshold_ms,
        }

    if conn is not None:
        cur = conn.execute(sql, params)
        return process_rows(cur)
    else:
        with get_db() as local_conn:
            cur = local_conn.execute(sql, params)
            return process_rows(cur)
