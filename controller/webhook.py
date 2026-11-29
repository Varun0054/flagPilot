"""FlagPilot Controller - Webhook Intake & Deduplication.

Implements Section 10.1 and FR-10.1 normative webhook dedup algorithm.
"""

import json
import hashlib
import logging
from datetime import datetime, timezone
from typing import Dict, Any, Tuple
from controller.database import get_db, get_immediate_db
from controller.audit import log_audit
from controller.engine import tick_engine

logger = logging.getLogger("flagpilot.webhook")


def strip_delivery_fields(obj: Any) -> Any:
    """Recursively remove received_at, timestamp, delivery_id to prevent duplicate hashing defeats."""
    if isinstance(obj, dict):
        return {
            k: strip_delivery_fields(v)
            for k, v in obj.items()
            if k not in ("received_at", "timestamp", "delivery_id")
        }
    elif isinstance(obj, list):
        return [strip_delivery_fields(x) for x in obj]
    return obj


def compute_webhook_dedup_key(payload: Dict[str, Any]) -> str:
    """Compute exact dedup key according to FR-10.1:
    (1) event_id -> 'event:' + event_id
    (2) id -> 'id:' + id
    (3) SHA256(canonical JSON) -> 'hash:' + sha256
    """
    data_dict = payload.get("data") if isinstance(payload.get("data"), dict) else {}

    ev_id = payload.get("event_id") or data_dict.get("event_id")
    if isinstance(ev_id, str) and ev_id.strip():
        return f"event:{ev_id.strip()}"

    i_id = payload.get("id") or data_dict.get("id")
    if isinstance(i_id, str) and i_id.strip():
        return f"id:{i_id.strip()}"

    cleaned = strip_delivery_fields(payload)
    canonical = json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "hash:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def process_webhook(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Process incoming Flagsmith webhook with dedup, audit, and immediate poll tick trigger (FR-10.1, FR-6.14)."""
    dedup_key = compute_webhook_dedup_key(payload)
    now_str = datetime.now(timezone.utc).isoformat()

    with get_immediate_db() as conn:
        existing = conn.execute("SELECT * FROM webhook_events WHERE dedup_key = ?", (dedup_key,)).fetchone()
        if existing:
            # Duplicate webhook delivery
            log_audit(
                conn=conn,
                actor="SYSTEM",
                source="WEBHOOK",
                action="WEBHOOK_DEDUPED",
                prev_state=None,
                new_state=None,
                reason=f"Duplicate event ignored: {dedup_key}",
            )
            return {"received": True, "deduped": True}

        # New webhook event
        conn.execute("INSERT INTO webhook_events (dedup_key, received_at) VALUES (?, ?)", (dedup_key, now_str))
        log_audit(
            conn=conn,
            actor="SYSTEM",
            source="WEBHOOK",
            action="WEBHOOK_RECEIVED",
            prev_state=None,
            new_state=None,
            reason=f"Webhook received with key: {dedup_key}",
        )

    # Webhook triggers immediate poll tick (FR-10.1 rule 3) - never mutates state directly
    try:
        tick_engine()
    except Exception as e:
        logger.error(f"Error executing poll tick triggered by webhook: {e}")

    return {"received": True, "deduped": False}
