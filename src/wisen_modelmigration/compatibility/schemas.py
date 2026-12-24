"""JSON Schema feature analysis for structured outputs and tool parameters.

Providers enforce schemas through constrained decoding that supports a *subset* of JSON
Schema, and the subsets are documented separately and change over time. This module does
not claim to know either provider's exact subset. It reports:

* whether the schema itself is valid (Draft 2020-12 meta-schema),
* which *structural* keywords it uses (types, properties, required, enum, ...), and
* which *value-constraint* keywords it uses (pattern, minimum, maxLength, format, ...),
  which may be ignored or rejected by provider-side enforcement. Those are reported as
  **unverified**: validate them in the application (this package does, with ``jsonschema``).

Strict-mode shape rules that both providers document are checked explicitly:
``additionalProperties: false`` on every object, and for OpenAI strict mode, every property
listed in ``required``.
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field

STRUCTURAL_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "items",
        "enum",
        "const",
        "additionalProperties",
        "anyOf",
        "$ref",
        "$defs",
        "definitions",
        "description",
        "title",
        "default",
        "$schema",
        "$id",
        "examples",
    }
)
CONSTRAINT_KEYWORDS = frozenset(
    {
        "pattern",
        "format",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "patternProperties",
        "propertyNames",
        "dependentRequired",
        "dependentSchemas",
        "prefixItems",
        "contains",
        "minContains",
        "maxContains",
        "oneOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
        "unevaluatedProperties",
        "unevaluatedItems",
        "contentEncoding",
        "contentMediaType",
    }
)
MAX_SCHEMA_DEPTH = 64


class SchemaAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    errors: list[str] = Field(default_factory=list)
    root_type: str | None = None
    structural_keywords: list[str] = Field(default_factory=list)
    constraint_keywords: list[str] = Field(default_factory=list)
    unknown_keywords: list[str] = Field(default_factory=list)
    objects_without_additional_properties_false: list[str] = Field(default_factory=list)
    properties_not_required: list[str] = Field(default_factory=list)
    max_depth: int = 0


def _walk(node: Any, path: str, depth: int, out: dict[str, Any]) -> None:
    if depth > MAX_SCHEMA_DEPTH:
        raise RecursionError("schema nested too deeply")
    out["max_depth"] = max(out["max_depth"], depth)
    if isinstance(node, list):
        for i, item in enumerate(node):
            _walk(item, f"{path}[{i}]", depth + 1, out)
        return
    if not isinstance(node, dict):
        return
    for key in node:
        if key in STRUCTURAL_KEYWORDS:
            out["structural"].add(key)
        elif key in CONSTRAINT_KEYWORDS:
            out["constraint"].add(key)
        else:
            out["unknown"].add(key)
    types = node.get("type")
    is_object = types == "object" or (isinstance(types, list) and "object" in types) or "properties" in node
    if is_object:
        if node.get("additionalProperties") is not False:
            out["open_objects"].append(path or "$")
        props = node.get("properties") or {}
        required = set(node.get("required") or [])
        for name in props:
            if name not in required:
                out["not_required"].append(f"{path or '$'}.{name}")
    for key in ("properties", "$defs", "definitions", "patternProperties", "dependentSchemas"):
        sub = node.get(key)
        if isinstance(sub, dict):
            for name, child in sub.items():
                _walk(child, f"{path}.{name}" if key == "properties" else f"{path}/{key}/{name}", depth + 1, out)
    for key in ("items", "additionalProperties", "not", "if", "then", "else", "contains", "propertyNames"):
        child = node.get(key)
        if isinstance(child, dict | list):
            _walk(child, f"{path}[{key}]", depth + 1, out)
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        child = node.get(key)
        if isinstance(child, list):
            _walk(child, f"{path}/{key}", depth + 1, out)


def analyze_schema(schema: Any) -> SchemaAnalysis:
    if not isinstance(schema, dict):
        return SchemaAnalysis(valid=False, errors=["schema must be a JSON object"])
    errors: list[str] = []
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        errors.append(f"invalid JSON Schema: {exc.message}")
    out: dict[str, Any] = {
        "structural": set(),
        "constraint": set(),
        "unknown": set(),
        "open_objects": [],
        "not_required": [],
        "max_depth": 0,
    }
    try:
        _walk(schema, "", 0, out)
    except RecursionError:
        errors.append(f"schema is nested deeper than {MAX_SCHEMA_DEPTH} levels")
    root_type = schema.get("type")
    return SchemaAnalysis(
        valid=not errors,
        errors=errors,
        root_type=root_type if isinstance(root_type, str) else None,
        structural_keywords=sorted(out["structural"]),
        constraint_keywords=sorted(out["constraint"]),
        unknown_keywords=sorted(out["unknown"]),
        objects_without_additional_properties_false=out["open_objects"][:50],
        properties_not_required=out["not_required"][:50],
        max_depth=out["max_depth"],
    )
