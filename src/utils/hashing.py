"""Deterministic canonical JSON hashing utilities."""

import hashlib
from typing import Any

import orjson


def canonical_sha256(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest over sorted-key canonical JSON."""
    serialized = orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)
    return hashlib.sha256(serialized).hexdigest()
