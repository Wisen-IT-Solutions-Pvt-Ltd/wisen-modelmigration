"""Structured-output validation with ``jsonschema`` (Draft 2020-12, format checking on)."""

from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field

MAX_ERRORS = 20
_MISSING = object()


class SchemaValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parsed: bool
    valid: bool
    value: Any = None
    errors: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    schema_error: str | None = None


def _path(parts: Any) -> str:
    text = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in parts)
    return "$" + text


def evaluate_schema(output: Any, schema: dict[str, Any], *, parse_strings: bool = True) -> SchemaValidationResult:
    """Validate ``output`` (a parsed value, or JSON text when ``parse_strings``) against ``schema``."""
    value = output
    if isinstance(output, str) and parse_strings:
        try:
            value = json.loads(output)
        except ValueError as exc:
            return SchemaValidationResult(parsed=False, valid=False, errors=[f"invalid JSON: {exc}"])
    elif output is None:
        return SchemaValidationResult(parsed=False, valid=False, errors=["no output"])
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        return SchemaValidationResult(
            parsed=True, valid=False, value=value, schema_error=f"invalid schema: {exc.message}"
        )
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors: list[str] = []
    missing: list[str] = []
    for error in sorted(validator.iter_errors(value), key=lambda e: list(e.absolute_path)):
        if len(errors) < MAX_ERRORS:
            errors.append(f"{_path(error.absolute_path)}: {error.message}")
        if (
            error.validator == "required"
            and isinstance(error.validator_value, list)
            and isinstance(error.instance, dict)
        ):
            for name in error.validator_value:
                if name not in error.instance:
                    missing.append(f"{_path(error.absolute_path)}.{name}")
    return SchemaValidationResult(parsed=True, valid=not errors, value=value, errors=errors, missing_fields=missing)


def get_path(value: Any, path: str) -> Any:
    """Resolve a dot path (``a.b.0.c``; a leading ``$.`` is optional). Returns ``_MISSING`` if absent."""
    if path in ("", "$"):
        return value
    current = value
    for part in path.removeprefix("$.").split("."):
        if isinstance(current, dict):
            if part not in current:
                return _MISSING
            current = current[part]
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return _MISSING
        else:
            return _MISSING
    return current


def is_missing(value: Any) -> bool:
    return value is _MISSING
