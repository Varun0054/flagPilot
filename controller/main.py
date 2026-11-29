"""FlagPilot Controller - FastAPI Application Entry Point.

Implements Section 10 API Contract, Section 11 localhost security binding,
and background poll loop with startup reconciliation.
"""

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, Request, Response, HTTPException, status, Query, Header
from fastapi.responses import RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from controller.config import settings
from controller.database import init_db, get_db
from controller.bucketing import preview_cohort
from controller.flagsmith_client import flagsmith_client
from controller.metrics import get_stage_metrics
from controller.engine import (
    start_rollout, retry_start, cancel_pending,
    pause_rollout, resume_rollout, tick_engine, reconcile_on_startup
)
from controller.rollback import initiate_rollback
from controller.traffic import generate_traffic, start_simulator
from controller.webhook import process_webhook

logging.basicConfig(
    level=logging.INFO,
    format='{"time": "%(asctime)s", "level": "%(levelname)s", "logger": "%(name)s", "message": "%(message)s"}'
)
logger = logging.getLogger("flagpilot.main")

# Background polling task handle
_poll_task: Optional[asyncio.Task] = None


async def poll_worker():
    logger.info(f"Starting engine poll loop (interval: {settings.poll_interval_sec}s)...")
    while True:
        try:
            await asyncio.to_thread(tick_engine)
        except Exception as e:
            logger.error(f"Error during poll tick: {e}")
        await asyncio.sleep(settings.poll_interval_sec)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Startup validation (FR-3.1)
    logger.info("Initializing FlagPilot Controller...")
    settings.validate_env()
    init_db()
    
    # 2. Restart reconciliation (FR-3.2, FR-3.3)
    logger.info("Executing startup restart reconciliation...")
    await asyncio.to_thread(reconcile_on_startup)

    # 3. Start background poll loop
    global _poll_task
    _poll_task = asyncio.create_task(poll_worker())
    logger.info("FlagPilot Controller startup complete.")

    yield

    # Shutdown
    if _poll_task:
        _poll_task.cancel()
        try:
            await _poll_task
        except asyncio.CancelledError:
            pass
    logger.info("FlagPilot Controller shut down cleanly.")


app = FastAPI(
    title="FlagPilot Controller",
    version="2.2",
    description="Safe Progressive Rollouts on Flagsmith",
    lifespan=lifespan,
)

# Enable CORS for local dashboard (:3000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.dashboard_url, "http://127.0.0.1:3000", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

FLAG_NAME_REGEX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def validate_flag_name(name: str) -> None:
    if not FLAG_NAME_REGEX.match(name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid flag name '{name}'. Must match ^[a-z0-9][a-z0-9_-]{{0,63}}$ per NFR-S4."
        )


# --- Request/Response Models ---

class CreateFlagRequest(BaseModel):
    name: str
    default_enabled: bool = False


class StartRolloutRequest(BaseModel):
    flag: str
    stages: List[int] = Field(default_factory=lambda: [10, 25, 50, 100])
    dwell_sec: int = 15
    error_limit: float = 0.05
    p95_threshold_ms: int = 800
    min_requests_per_stage: int = 30
    required_consecutive_failures: int = 2


class FlagActionRequest(BaseModel):
    flag: str


class KillRequest(BaseModel):
    flag: str
    reason: str


class ErrorSimulatorRequest(BaseModel):
    flag: str
    error_rate: float = 0.25
    duration_sec: int = 60


class LatencySimulatorRequest(BaseModel):
    flag: str
    p95_ms: int = 5200
    duration_sec: int = 60


# --- Endpoints ---

@app.get("/")
def root():
    """Redirect root requests to the Next.js dashboard UI."""
    return RedirectResponse(url="http://127.0.0.1:3000")


@app.get("/health")
def health():
    """Liveness check endpoint."""
    return {"status": "ok", "version": "2.2", "db": "ok"}


@app.get("/flags")
def list_flags():
    """List flags from Flagsmith and local database."""
    with get_db() as conn:
        flags = [dict(r) for r in conn.execute("SELECT * FROM flags ORDER BY id DESC").fetchall()]
    return {"flags": flags}


@app.post("/flags", status_code=status.HTTP_201_CREATED)
def create_flag(req: CreateFlagRequest):
    """Create a new flag and immediately snapshot baseline."""
    validate_flag_name(req.name)
    feat = flagsmith_client.create_feature_if_missing(req.name, req.default_enabled)
    baseline = flagsmith_client.snapshot_baseline(req.name)
    with get_db() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO flags (name, default_value, environment_id, created_at)
            VALUES (?, ?, ?, ?)
        """, (req.name, str(req.default_enabled), settings.flagsmith_environment_id, baseline["snapshotted_at"]))
    return {"feature": feat, "baseline": baseline}


@app.get("/cohort/{flag}")
def get_cohort_preview(flag: str, stage: int = Query(10)):
    """Measured cohort count across the 200 demo identities (FR-5.4, FR-5.5)."""
    validate_flag_name(flag)
    return preview_cohort(flag, stage)


@app.post("/rollout/start")
def api_start_rollout(req: StartRolloutRequest, idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Start rollout with validation, atomic active check under BEGIN IMMEDIATE, and PENDING gate (FR-6.1–FR-6.3)."""
    validate_flag_name(req.flag)
    try:
        res = start_rollout(
            flag_name=req.flag,
            stages=req.stages,
            dwell_sec=req.dwell_sec,
            error_limit=req.error_limit,
            p95_threshold_ms=req.p95_threshold_ms,
            min_requests_per_stage=req.min_requests_per_stage,
            required_consecutive_failures=req.required_consecutive_failures,
            actor="HUMAN",
            source="DASHBOARD",
            idempotency_key=idempotency_key,
        )
        return res
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except KeyError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@app.post("/rollout/retry-start")
def api_retry_start(req: FlagActionRequest):
    """Retry a PENDING start (FR-6.5)."""
    validate_flag_name(req.flag)
    try:
        return retry_start(req.flag, actor="HUMAN", source="DASHBOARD")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@app.post("/rollout/cancel")
def api_cancel_pending(req: FlagActionRequest):
    """Cancel a PENDING rollout -> FAILED (FR-6.5)."""
    validate_flag_name(req.flag)
    try:
        return cancel_pending(req.flag, actor="HUMAN", source="DASHBOARD")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@app.get("/rollout/{flag}/status")
def get_rollout_status(flag: str):
    """Get current rollout status, counters, and metrics."""
    validate_flag_name(flag)
    with get_db() as conn:
        row = conn.execute("""
            SELECT r.*, f.name as flag_name
            FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE f.name = ?
            ORDER BY r.id DESC LIMIT 1
        """, (flag,)).fetchone()

    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No rollout found for flag {flag}")

    stages = json.loads(row["stages_json"])
    current_idx = row["current_stage_idx"]
    current_stage = stages[current_idx]

    metrics = get_stage_metrics(
        rollout_id=row["id"],
        stage=current_stage,
        effective_window_start=row["stage_started_at"],
        error_limit=row["error_limit"],
        p95_threshold_ms=row["p95_threshold_ms"],
    )

    return {
        "id": row["id"],
        "flag": flag,
        "status": row["status"],
        "stage": current_stage,
        "current_stage_idx": current_idx,
        "stages": stages,
        "rollback_status": row["rollback_status"],
        "rollback_target": row["rollback_target"],
        "rollback_reason": row["rollback_reason"],
        "consecutive_failures": row["consecutive_failures"],
        "min_requests_per_stage": row["min_requests_per_stage"],
        "failed_signals": metrics["failed_signals"],
        "verdict": metrics["verdict"],
        "cohort_requests": metrics["cohort_requests"],
        "cohort_error_rate": metrics["cohort_error_rate"],
        "cohort_p95_ms": metrics["cohort_p95_ms"],
        "paused_total_sec": row["paused_total_sec"],
        "stage_started_at": row["stage_started_at"],
        "updated_at": row["updated_at"],
    }


@app.get("/rollout/{flag}/metrics")
def get_rollout_metrics(flag: str):
    """Normative metrics shape required by FR-12.4."""
    validate_flag_name(flag)
    with get_db() as conn:
        row = conn.execute("""
            SELECT r.* FROM rollouts r
            JOIN flags f ON r.flag_id = f.id
            WHERE f.name = ?
            ORDER BY r.id DESC LIMIT 1
        """, (flag,)).fetchone()

    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No rollout found for flag {flag}")

    stages = json.loads(row["stages_json"])
    current_stage = stages[row["current_stage_idx"]]

    return get_stage_metrics(
        rollout_id=row["id"],
        stage=current_stage,
        effective_window_start=row["stage_started_at"],
        error_limit=row["error_limit"],
        p95_threshold_ms=row["p95_threshold_ms"],
    )


@app.post("/rollout/pause")
def api_pause_rollout(req: FlagActionRequest):
    """Manual pause: RUNNING only -> PAUSED (FR-6.10, FR-6.11)."""
    validate_flag_name(req.flag)
    try:
        return pause_rollout(req.flag, actor="HUMAN", source="DASHBOARD")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@app.post("/rollout/resume")
def api_resume_rollout(req: FlagActionRequest):
    """Manual resume: PAUSED or PAUSED_NEEDS_TRAFFIC -> RUNNING (FR-6.9, FR-6.11)."""
    validate_flag_name(req.flag)
    try:
        return resume_rollout(req.flag, actor="HUMAN", source="DASHBOARD")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@app.post("/rollback/panic")
def api_panic_rollback(req: FlagActionRequest, idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Panic rollback to last safe stage (§9.2, §9.5)."""
    validate_flag_name(req.flag)
    try:
        return initiate_rollback(
            flag_name=req.flag,
            is_kill=False,
            actor="HUMAN",
            source="DASHBOARD",
            reason="HUMAN_PANIC",
            idempotency_key=idempotency_key,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@app.post("/rollback/kill")
def api_kill_rollback(req: KillRequest, idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Kill rollback to OFF. Reason is required (min 3 chars) per §9.2, §9.5."""
    validate_flag_name(req.flag)
    if not req.reason or len(req.reason.strip()) < 3:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reason is required (min 3 chars) for Kill per §9.2")
    try:
        return initiate_rollback(
            flag_name=req.flag,
            is_kill=True,
            actor="HUMAN",
            source="DASHBOARD",
            reason=req.reason.strip(),
            idempotency_key=idempotency_key,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@app.post("/webhook/flagsmith")
def webhook_intake(payload: Dict[str, Any]):
    """Flagsmith webhook receiver with exact dedup key and stale check (FR-10.1)."""
    return process_webhook(payload)


@app.get("/generate-traffic")
def api_generate_traffic(
    cohort_requests: int = Query(40),
    baseline_requests: int = Query(40),
    flag: Optional[str] = Query(None),
):
    """Generate cohort-aware traffic cycling demo identities in round-robin order (FR-8.1–FR-8.6)."""
    try:
        return generate_traffic(
            flag_name=flag,
            cohort_requests=cohort_requests,
            baseline_requests=baseline_requests,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except KeyError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"error": "no_matching_identities"})


@app.post("/simulate/errors")
def api_simulate_errors(req: ErrorSimulatorRequest):
    """Start error simulator (FR-8.7, FR-8.8). Auto-expires at active_until."""
    validate_flag_name(req.flag)
    try:
        return start_simulator(
            flag_name=req.flag,
            sim_type="error",
            param_value=req.error_rate,
            duration_sec=req.duration_sec,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@app.post("/simulate/latency")
def api_simulate_latency(req: LatencySimulatorRequest):
    """Start latency simulator (FR-8.9). Auto-expires at active_until."""
    validate_flag_name(req.flag)
    try:
        return start_simulator(
            flag_name=req.flag,
            sim_type="latency",
            param_value=float(req.p95_ms),
            duration_sec=req.duration_sec,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@app.get("/audit/{flag}")
def get_audit_feed(flag: str, limit: int = Query(50, le=200), cursor: Optional[int] = Query(None)):
    """Paginated immutable audit feed, newest first (Section 10.2)."""
    validate_flag_name(flag)
    with get_db() as conn:
        flag_row = conn.execute("SELECT id FROM flags WHERE name = ?", (flag,)).fetchone()
        if not flag_row:
            return {"audit": [], "next_cursor": None}

        flag_id = flag_row["id"]
        if cursor is not None:
            rows = conn.execute("""
                SELECT * FROM audit
                WHERE flag_id = ? AND id < ?
                ORDER BY id DESC LIMIT ?
            """, (flag_id, cursor, limit)).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM audit
                WHERE flag_id = ?
                ORDER BY id DESC LIMIT ?
            """, (flag_id, limit)).fetchall()

        audit_list = [dict(r) for r in rows]
        next_cursor = audit_list[-1]["id"] if (len(audit_list) == limit) else None

    return {"audit": audit_list, "next_cursor": next_cursor}
