"""FlagPilot Controller - Deterministic Identity Bucketing.

Implements Section 5 normative bucket formula and cohort preview.
"""

import hashlib
from typing import List, Tuple
from controller.config import settings

DEMO_IDENTITIES: List[str] = [f"user-{i:03d}" for i in range(200)]


def bucket_for(flag_name: str, identity: str) -> int:
    """Normative bucket formula (FR-5.1):
    bucket = int(SHA256(flag_name + ':' + identity).hexdigest(), 16) % 100
    
    If BUCKET_HASH_SALT is configured, it is appended to the hash payload.
    """
    salt = settings.bucket_hash_salt
    raw = f"{flag_name}:{identity}"
    if salt:
        raw = f"{raw}:{salt}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return int(digest, 16) % 100


def is_identity_in_cohort(flag_name: str, identity: str, threshold: int) -> Tuple[bool, int]:
    """Check if an identity falls into the cohort for a given threshold.
    
    Returns (is_cohort, bucket).
    """
    bucket = bucket_for(flag_name, identity)
    return (bucket < threshold), bucket


def preview_cohort(flag_name: str, threshold: int) -> dict:
    """Evaluate bucket formula for all 200 demo identities and return measured count (FR-5.4, FR-5.5)."""
    matching = [ident for ident in DEMO_IDENTITIES if bucket_for(flag_name, ident) < threshold]
    return {
        "flag": flag_name,
        "threshold": threshold,
        "matching_identities": len(matching),
        "total_identities": len(DEMO_IDENTITIES),
        "sample_identities": matching[:10],
    }
