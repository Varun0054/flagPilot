"""FlagPilot Controller - Audit Logging Layer.

Implements Section 12.1 and FR-12.5 normative Actor × Source validation.
"""

import json
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Optional, Any
from controller.database import get_db

logger = logging.getLogger("flagpilot.audit")

ALLOWED_PAIRS = {
    ("HUMAN", "DASHBOARD"),
    ("HUMAN", "API"),
    ("AUTO", "ENGINE"),
    ("AUTO", "STARTUP"),
    ("SYSTEM", "WEBHOOK"),
    ("SYSTEM", "SIMULATOR"),
    ("SYSTEM", "TRAFFIC"),
    ("SYSTEM", "UNKNOWN"),
}


class InvalidAuditActorSourceError(Exception):
    """Raised when an invalid actor/source pair is submitted (FR-12.5)."""
    pass


def log_audit(
    conn: Optional[sqlite3.Connection],
    actor: str,
    source: str,
    action: str,
    flag_id: Optional[int] = None,
    rollout_id: Optional[int] = None,
    prev_state: Optional[str] = None,
    new_state: Optional[str] = None,
    reason: Optional[str] = None,
    metrics_snapshot: Optional[Any] = None,
    idempotency_key: Optional[str] = None,
) -> int:
    """Write an immutable audit log entry.
    
    Validates (actor, source) pair against §12.1.
    Rejects illegal pairs with 500 error / InvalidAuditActorSourceError (FR-12.5).
    """
    pair = (actor, source)
    if pair not in ALLOWED_PAIRS:
        err_msg = f"Audit validation failed: invalid actor/source pair ({actor}, {source}). Rejected per FR-12.5."
        logger.error(err_msg)
        raise InvalidAuditActorSourceError(err_msg)
    
    if pair == ("SYSTEM", "UNKNOWN"):
        logger.warning(f"Audit log using fallback pair (SYSTEM, UNKNOWN) for action: {action}")

    metrics_json = None
    if metrics_snapshot is not None:
        if isinstance(metrics_snapshot, str):
            metrics_json = metrics_snapshot
        else:
            metrics_json = json.dumps(metrics_snapshot, sort_keys=True)

    now = datetime.now(timezone.utc).isoformat()

    sql = """
    INSERT INTO audit (
        flag_id, rollout_id, actor, source, action,
        prev_state, new_state, reason, metrics_snapshot_json,
        idempotency_key, created_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    params = (
        flag_id, rollout_id, actor, source, action,
        prev_state, new_state, reason, metrics_json,
        idempotency_key, now
    )

    if conn is not None:
        cur = conn.execute(sql, params)
        return cur.lastrowid # type: ignore
    else:
        with get_db() as local_conn:
            cur = local_conn.execute(sql, params)
            return cur.lastrowid # type: ignore
