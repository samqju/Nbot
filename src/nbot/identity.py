"""Deterministic identifiers for replayable V6 records."""

import json
from uuid import NAMESPACE_URL, uuid5


def stable_id(namespace: str, *parts: str) -> str:
    """Create a deterministic UUIDv5 from a named namespace and ordered parts."""
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("namespace must be a non-empty string")
    if not parts:
        raise ValueError("at least one identity part is required")
    if any(not isinstance(part, str) for part in parts):
        raise TypeError("identity parts must all be strings")
    canonical = json.dumps([namespace, *parts], ensure_ascii=False, separators=(",", ":"))
    return str(uuid5(NAMESPACE_URL, f"nbot:v6:{canonical}"))
