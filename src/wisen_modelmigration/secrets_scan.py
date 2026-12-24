"""Detect credentials placed in configuration (keys at any depth, and credential-shaped values)."""

from __future__ import annotations

import re
from typing import Any

SECRET_KEY_NAMES = (
    "api_key",
    "apikey",
    "api-key",
    "x-api-key",
    "authorization",
    "auth_token",
    "access_token",
    "bearer",
    "secret",
    "password",
    "credentials",
    "private_key",
)
_VALUE_PATTERNS = (
    re.compile(r"^\s*bearer\s+\S{8,}", re.I),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
)


def find_secrets(value: Any, path: str = "", depth: int = 0) -> list[str]:
    """Return the paths of values that look like credentials."""
    if depth > 50:
        return []
    hits: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            name = str(key).lower()
            here = f"{path}.{key}".lstrip(".")
            if any(h in name for h in SECRET_KEY_NAMES) and child not in (None, "", {}, []):
                hits.append(here)
            else:
                hits += find_secrets(child, here, depth + 1)
    elif isinstance(value, list):
        for i, child in enumerate(value):
            hits += find_secrets(child, f"{path}[{i}]", depth + 1)
    elif isinstance(value, str) and any(p.search(value) for p in _VALUE_PATTERNS):
        hits.append(path or "$")
    return hits
