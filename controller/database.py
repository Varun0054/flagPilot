"""FlagPilot Controller - SQLite Data Layer.

Implements Section 4 normative schema, indexes, audit triggers, and concurrency control.
"""

import os
import sqlite3
from contextlib import contextmanager
from typing import Generator
from controller.config import settings

def get_db_path() -> str:
    db_url = settings.database_url
    if db_url.startswith("sqlite:///"):
        path = db_url[len("sqlite:///"):]
    elif db_url.startswith("sqlite://"):
        path = db_url[len("sqlite://"):]
    else:
        path = db_url
    
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    return path


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path(), timeout=10.0)
    conn.isolation_level = None  # Autocommit mode to allow PRAGMA journal_mode
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def get_db() -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection()
    conn.execute("BEGIN")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


@contextmanager
def get_immediate_db() -> Generator[sqlite3.Connection, None, None]:
    """Context manager acquiring a BEGIN IMMEDIATE transaction for atomic single-writer operations (FR-6.12)."""
    conn = get_connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Initialize SQLite tables, triggers, and indexes strictly according to Section 4."""
    with get_db() as conn:
        # 1. flags table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS flags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            default_value TEXT NOT NULL,
            environment_id TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)

        # 2. rollouts table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS rollouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            flag_id INTEGER NOT NULL REFERENCES flags(id),
            stages_json TEXT NOT NULL,
            current_stage_idx INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            stage_started_at TEXT NOT NULL,
            paused_total_sec INTEGER NOT NULL DEFAULT 0,
            pause_started_at TEXT,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            error_limit REAL NOT NULL,
            p95_threshold_ms INTEGER NOT NULL,
            min_requests_per_stage INTEGER NOT NULL,
            required_consecutive_failures INTEGER NOT NULL,
            baseline_json TEXT NOT NULL,
            rollback_status TEXT NOT NULL DEFAULT 'NOT_STARTED',
            rollback_target TEXT,
            rollback_reason TEXT,
            idempotency_key TEXT UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """)

        # 3. requests table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rollout_id INTEGER NOT NULL,
            flag_id INTEGER NOT NULL,
            identity TEXT NOT NULL,
            bucket INTEGER NOT NULL,
            is_cohort INTEGER NOT NULL,
            stage INTEGER NOT NULL,
            status TEXT NOT NULL,
            latency_ms INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        """)

        # 4. audit table
        conn.execute("""
        CREATE TABLE IF NOT EXISTS audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            flag_id INTEGER,
            rollout_id INTEGER,
            actor TEXT NOT NULL,
            source TEXT NOT NULL,
            action TEXT NOT NULL,
            prev_state TEXT,
            new_state TEXT,
            reason TEXT,
            metrics_snapshot_json TEXT,
            idempotency_key TEXT UNIQUE,
            created_at TEXT NOT NULL
        );
        """)

        # 5. Webhook dedup table (FR-10.1)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS webhook_events (
            dedup_key TEXT UNIQUE NOT NULL,
            received_at TEXT NOT NULL
        );
        """)

        # 6. Simulator state table (FR-8.8)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS simulators (
            flag_name TEXT PRIMARY KEY,
            sim_type TEXT NOT NULL,
            param_value REAL NOT NULL,
            active_until TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)

        # Indexes (Section 4.3)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_requests_rollout_stage_created ON requests(rollout_id, stage, created_at);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_flag_created ON audit(flag_id, created_at);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rollouts_flag_status ON rollouts(flag_id, status);")

        # Triggers for Audit Immutability (Section 4.2)
        conn.execute("""
        CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
        BEGIN
            SELECT RAISE(ABORT, 'audit is immutable');
        END;
        """)

        conn.execute("""
        CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
        BEGIN
            SELECT RAISE(ABORT, 'audit is immutable');
        END;
        """)
