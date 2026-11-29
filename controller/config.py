"""FlagPilot Controller - Configuration and Environment Validation.

Implements FR-3.1 and Appendix A normative requirements.
"""

import os
import sys
import logging
from typing import Optional
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("flagpilot.config")

REQUIRED_ENV_VARS = [
    "FLAGSMITH_API_KEY",
    "FLAGSMITH_ENVIRONMENT_ID",
]

ALL_VARS_METADATA = [
    "FLAGSMITH_API_URL_INTERNAL",
    "FLAGSMITH_API_URL_EXTERNAL",
    "FLAGSMITH_ENVIRONMENT_ID",
    "FLAGSMITH_API_KEY",
    "DATABASE_URL",
    "POLL_INTERVAL_SEC",
    "DEFAULT_DWELL_SEC",
    "DEMO_DWELL_SEC",
    "DEFAULT_ERROR_THRESHOLD",
    "DEFAULT_P95_MS",
    "MIN_REQUESTS_PER_STAGE",
    "REQUIRED_CONSECUTIVE_FAILURES",
    "BUCKET_HASH_SALT",
    "DASHBOARD_URL",
    "CONTROLLER_URL",
]


class Settings:
    def __init__(self) -> None:
        self.validate_env()
        self.flagsmith_api_key: str = os.getenv("FLAGSMITH_API_KEY", "").strip()
        self.flagsmith_environment_id: str = os.getenv("FLAGSMITH_ENVIRONMENT_ID", "").strip()
        self.flagsmith_api_url_internal: str = os.getenv("FLAGSMITH_API_URL_INTERNAL", "http://flagsmith:8000").rstrip("/")
        self.flagsmith_api_url_external: str = os.getenv("FLAGSMITH_API_URL_EXTERNAL", "http://127.0.0.1:8001").rstrip("/")
        
        # When running outside Docker container, prefer EXTERNAL or whichever is reachable
        self.database_url: str = os.getenv("DATABASE_URL", "sqlite:///./flagpilot.db").strip()
        self.poll_interval_sec: int = int(os.getenv("POLL_INTERVAL_SEC", "10"))
        self.default_dwell_sec: int = int(os.getenv("DEFAULT_DWELL_SEC", "60"))
        self.demo_dwell_sec: int = int(os.getenv("DEMO_DWELL_SEC", "15"))
        self.default_error_threshold: float = float(os.getenv("DEFAULT_ERROR_THRESHOLD", "0.05"))
        self.default_p95_ms: int = int(os.getenv("DEFAULT_P95_MS", "800"))
        self.min_requests_per_stage: int = int(os.getenv("MIN_REQUESTS_PER_STAGE", "30"))
        self.required_consecutive_failures: int = int(os.getenv("REQUIRED_CONSECUTIVE_FAILURES", "2"))
        self.bucket_hash_salt: str = os.getenv("BUCKET_HASH_SALT", "")
        self.dashboard_url: str = os.getenv("DASHBOARD_URL", "http://127.0.0.1:3000").rstrip("/")
        self.controller_url: str = os.getenv("CONTROLLER_URL", "http://127.0.0.1:8000").rstrip("/")

    @staticmethod
    def validate_env() -> None:
        """Validate every required env var (FR-3.1).
        
        Missing var -> exit non-zero with the var name in the log.
        MUST NOT start with defaults for security-sensitive vars.
        Never log secret keys directly (NFR-S3).
        """
        missing = []
        for var in REQUIRED_ENV_VARS:
            val = os.getenv(var)
            if not val or not val.strip():
                missing.append(var)
        
        if missing:
            msg = f"FATAL: Missing required environment variable(s): {', '.join(missing)}"
            print(msg, file=sys.stderr)
            logger.critical(msg)
            sys.exit(1)

        key_present = "yes" if os.getenv("FLAGSMITH_API_KEY", "").strip() else "no"
        logger.info(f"Startup validation passed. API key present: {key_present}")


settings = Settings()
