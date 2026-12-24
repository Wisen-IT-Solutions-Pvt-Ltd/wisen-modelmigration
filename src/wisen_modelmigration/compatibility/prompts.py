"""Prompt migration assessment (detection only; prompts are never rewritten)."""

from __future__ import annotations

import difflib
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models.configuration import MigrationConfig, ToolDefinition

PROVIDER_TERMS = {
    "openai": re.compile(r"\b(openai|chatgpt|gpt-?\d[\w.-]*|developer message|function[_ ]call(?:ing)?)\b", re.I),
    "anthropic": re.compile(r"\b(anthropic|claude|tool_use|human:|assistant:)\b", re.I),
}


class PromptFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    severity: Literal["warning", "info"]
    message: str
    evidence: list[str] = Field(default_factory=list)


class PromptAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_instructions_chars: int
    target_instructions_chars: int
    similarity: float | None
    adaptation_id: str | None = None
    adaptation_version: str | None = None
    findings: list[PromptFinding] = Field(default_factory=list)


def _mentions(text: str, names: list[str]) -> list[str]:
    return [n for n in names if re.search(rf"\b{re.escape(n)}\b", text)]


def assess_prompt_migration(
    source_instructions: str | None,
    target_instructions: str | None,
    *,
    target_provider: str,
    tools: list[ToolDefinition] | None = None,
    source_messages: list[dict[str, Any]] | None = None,
    target_messages: list[dict[str, Any]] | None = None,
    adaptation_id: str | None = None,
    adaptation_version: str | None = None,
) -> PromptAssessment:
    src = source_instructions or ""
    tgt = target_instructions or ""
    findings: list[PromptFinding] = []
    if src and not tgt:
        findings.append(
            PromptFinding(
                code="INSTRUCTIONS_MISSING",
                severity="warning",
                message="the target has no instructions; the source has",
            )
        )
    similarity = difflib.SequenceMatcher(a=src, b=tgt, autojunk=False).ratio() if src or tgt else None
    if src and tgt and src != tgt:
        findings.append(
            PromptFinding(
                code="INSTRUCTIONS_CHANGED",
                severity="info",
                message=f"target instructions differ from the source (similarity {similarity:.2f})",
            )
        )
    tool_names = [t.name for t in tools or []]
    lost = sorted(set(_mentions(src, tool_names)) - set(_mentions(tgt, tool_names)))
    if lost:
        findings.append(
            PromptFinding(
                code="TOOL_INSTRUCTIONS_NOT_CARRIED",
                severity="warning",
                message="tools mentioned in the source instructions are not mentioned in the target instructions",
                evidence=lost,
            )
        )
    for provider, pattern in PROVIDER_TERMS.items():
        if provider == target_provider:
            continue
        hits = sorted({m.group(0) for m in pattern.finditer(tgt)})
        if hits:
            findings.append(
                PromptFinding(
                    code="PROVIDER_SPECIFIC_WORDING",
                    severity="warning",
                    message=f"the target instructions mention {provider}-specific terms",
                    evidence=hits[:10],
                )
            )
    if source_messages is not None and target_messages is not None:
        s_roles = [m.get("role") for m in source_messages]
        t_roles = [m.get("role") for m in target_messages]
        if len(source_messages) != len(target_messages):
            findings.append(
                PromptFinding(
                    code="MESSAGE_COUNT_CHANGED",
                    severity="warning",
                    message=f"{len(source_messages)} source messages vs {len(target_messages)} target messages",
                )
            )
        elif s_roles != t_roles:
            findings.append(
                PromptFinding(code="MESSAGE_ORDER_CHANGED", severity="warning", message="message roles or order differ")
            )
        s_users = [str(m.get("content")) for m in source_messages if m.get("role") == "user"]
        t_users = [str(m.get("content")) for m in target_messages if m.get("role") == "user"]
        if s_users != t_users:
            findings.append(
                PromptFinding(code="USER_MESSAGES_CHANGED", severity="warning", message="user message content differs")
            )
    return PromptAssessment(
        source_instructions_chars=len(src),
        target_instructions_chars=len(tgt),
        similarity=similarity,
        adaptation_id=adaptation_id,
        adaptation_version=adaptation_version,
        findings=findings,
    )


def assess_config_prompts(config: MigrationConfig) -> PromptAssessment:
    adapter = config.prompt_adapter
    return assess_prompt_migration(
        config.request_policy.instructions,
        config.target_instructions(),
        target_provider=config.target.provider,
        tools=config.request_policy.tools,
        adaptation_id=adapter.id if adapter else None,
        adaptation_version=adapter.version if adapter else None,
    )
