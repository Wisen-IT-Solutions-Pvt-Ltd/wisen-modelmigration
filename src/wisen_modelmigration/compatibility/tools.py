"""Tool definition rendering and comparison."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models.configuration import ToolDefinition


def render_openai_tool(tool: ToolDefinition) -> dict[str, Any]:
    """A Responses API function tool (flat shape: type, name, description, parameters, strict)."""
    out: dict[str, Any] = {"type": "function", "name": tool.name, "parameters": tool.parameters}
    if tool.description:
        out["description"] = tool.description
    if tool.strict is not None:
        out["strict"] = tool.strict
    return out


def render_anthropic_tool(tool: ToolDefinition) -> dict[str, Any]:
    """A Messages API client tool (name, description, input_schema, optional strict)."""
    out: dict[str, Any] = {"name": tool.name, "input_schema": tool.parameters}
    if tool.description:
        out["description"] = tool.description
    if tool.strict:
        out["strict"] = True
    return out


class ToolDefinitionChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    kind: Literal[
        "missing_on_target",
        "added_on_target",
        "required_added",
        "required_removed",
        "property_removed",
        "property_type_changed",
        "description_changed",
        "strict_changed",
    ]
    detail: str


class ToolDefinitionDiff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changes: list[ToolDefinitionChange] = Field(default_factory=list)

    @property
    def breaking(self) -> list[ToolDefinitionChange]:
        return [
            c
            for c in self.changes
            if c.kind in ("missing_on_target", "required_added", "property_removed", "property_type_changed")
        ]


def compare_tool_definitions(source: list[ToolDefinition], target: list[ToolDefinition]) -> ToolDefinitionDiff:
    """Compare two tool sets (for example the original and an adapted configuration)."""
    s = {t.name: t for t in source}
    t = {t.name: t for t in target}
    changes: list[ToolDefinitionChange] = []
    for name in sorted(s.keys() - t.keys()):
        changes.append(ToolDefinitionChange(tool=name, kind="missing_on_target", detail="not defined on the target"))
    for name in sorted(t.keys() - s.keys()):
        changes.append(ToolDefinitionChange(tool=name, kind="added_on_target", detail="only defined on the target"))
    for name in sorted(s.keys() & t.keys()):
        a, b = s[name], t[name]
        a_req, b_req = set(a.parameters.get("required") or []), set(b.parameters.get("required") or [])
        for field in sorted(b_req - a_req):
            changes.append(ToolDefinitionChange(tool=name, kind="required_added", detail=field))
        for field in sorted(a_req - b_req):
            changes.append(ToolDefinitionChange(tool=name, kind="required_removed", detail=field))
        a_props = a.parameters.get("properties") or {}
        b_props = b.parameters.get("properties") or {}
        for field in sorted(set(a_props) - set(b_props)):
            changes.append(ToolDefinitionChange(tool=name, kind="property_removed", detail=field))
        for field in sorted(set(a_props) & set(b_props)):
            at, bt = (a_props[field] or {}).get("type"), (b_props[field] or {}).get("type")
            if at != bt:
                changes.append(
                    ToolDefinitionChange(tool=name, kind="property_type_changed", detail=f"{field}: {at} -> {bt}")
                )
        if a.description != b.description:
            changes.append(ToolDefinitionChange(tool=name, kind="description_changed", detail="description differs"))
        if bool(a.strict) != bool(b.strict):
            changes.append(ToolDefinitionChange(tool=name, kind="strict_changed", detail=f"{a.strict} -> {b.strict}"))
    return ToolDefinitionDiff(changes=changes)
