"""Request compatibility analysis.

``check_compatibility`` compares how a source and a target configuration express the same
application requirements and returns explicit findings.

Statuses:

* ``COMPATIBLE`` - every checked requirement can be represented on the target under the rules
  documented here. It does **not** mean the target behaves the same.
* ``REQUIRES_ADAPTATION`` - the requirements can be met after documented changes.
* ``INCOMPATIBLE`` - at least one requirement cannot be represented on the target.
* ``UNKNOWN`` - at least one requirement depends on model capabilities that were not declared.

The worst finding decides the status (INCOMPATIBLE > REQUIRES_ADAPTATION > UNKNOWN > COMPATIBLE).
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models.configuration import MigrationConfig, ModelTarget, NamedToolChoice, RequestPolicy
from .catalog import (
    ANTHROPIC_BETA_ONLY,
    ANTHROPIC_REMOVED,
    CATALOG_CHECKED,
    CATALOGS,
    OPENAI_HOSTED_TOOL_TYPES,
    TOOL_NAME_PATTERN,
)
from .schemas import analyze_schema


class CompatibilityStatus(StrEnum):
    COMPATIBLE = "COMPATIBLE"
    REQUIRES_ADAPTATION = "REQUIRES_ADAPTATION"
    INCOMPATIBLE = "INCOMPATIBLE"
    UNKNOWN = "UNKNOWN"


Severity = Literal["blocking", "adaptation", "unverified", "info"]
_RANK = {"blocking": 3, "adaptation": 2, "unverified": 1, "info": 0}


class CompatibilityIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    severity: Severity
    title: str
    side: Literal["source", "target", "both"] = "target"
    parameter: str | None = None
    source: str | None = None
    target: str | None = None
    finding: str
    recommendation: str


class CompatibilityReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: CompatibilityStatus
    source: str
    target: str
    issues: list[CompatibilityIssue] = Field(default_factory=list)
    checked: list[str] = Field(default_factory=list)
    catalog: str = CATALOG_CHECKED
    disclaimer: str = (
        "COMPATIBLE means the checked configuration can be represented on the target under this "
        "package's documented rules. It does not guarantee equivalent model behaviour."
    )

    @property
    def recommendations(self) -> list[str]:
        seen: dict[str, None] = {}
        for issue in sorted(self.issues, key=lambda i: -_RANK[i.severity]):
            if issue.severity != "info":
                seen.setdefault(issue.recommendation, None)
        return list(seen)

    def by_severity(self, severity: Severity) -> list[CompatibilityIssue]:
        return [i for i in self.issues if i.severity == severity]

    def render_text(self) -> str:
        lines = [f"Compatibility: {self.status.value}  ({self.source} -> {self.target})", ""]
        for issue in sorted(self.issues, key=lambda i: -_RANK[i.severity]):
            lines += [f"[{issue.severity.upper()}] {issue.code}", f"  {issue.title}"]
            if issue.source:
                lines.append(f"  Source: {issue.source}")
            if issue.target:
                lines.append(f"  Target: {issue.target}")
            lines += [f"  Finding: {issue.finding}", f"  Recommendation: {issue.recommendation}", ""]
        lines.append(self.disclaimer)
        return "\n".join(lines)


class _Collector:
    def __init__(self) -> None:
        self.issues: list[CompatibilityIssue] = []
        self.checked: list[str] = []

    def add(self, code: str, severity: Severity, title: str, finding: str, recommendation: str, **kw: Any) -> None:
        self.issues.append(
            CompatibilityIssue(
                code=code, severity=severity, title=title, finding=finding, recommendation=recommendation, **kw
            )
        )


def _api_name(target: ModelTarget) -> str:
    return "OpenAI Responses API" if target.provider == "openai" else "Anthropic Messages API"


# --------------------------------------------------------------------------- native parameters


def _check_native_parameters(target: ModelTarget, side: Literal["source", "target"], c: _Collector) -> None:
    catalog = CATALOGS[target.provider]
    for name, value in target.request_parameters.items():
        info = catalog.get(name)
        if target.provider == "anthropic" and name in ANTHROPIC_REMOVED:
            c.add(
                "PARAMETER_REMOVED",
                "blocking",
                f"{name} is not accepted by the current Anthropic Messages API",
                f"{name}: {ANTHROPIC_REMOVED[name]}.",
                f"Remove {name} from the {side} request_parameters.",
                side=side,
                parameter=name,
            )
            continue
        if target.provider == "anthropic" and name in ANTHROPIC_BETA_ONLY:
            c.add(
                "BETA_PARAMETER",
                "blocking",
                f"{name} needs the Anthropic beta endpoint",
                f"{name} is only accepted by client.beta.messages; the adapter calls the GA Messages endpoint.",
                f"Remove {name}, or evaluate this feature outside wisen-modelmigration.",
                side=side,
                parameter=name,
            )
            continue
        if info is None:
            c.add(
                "UNLISTED_PARAMETER",
                "unverified",
                f"{name} is not a documented {_api_name(target)} parameter",
                f"{name} is not in the parameter catalog ({CATALOG_CHECKED}); the SDK will reject unknown "
                "keyword arguments.",
                "Check the parameter name against the provider documentation, or pass it through extra_body.",
                side=side,
                parameter=name,
            )
            continue
        if info.managed_by_policy:
            c.add(
                "PARAMETER_MANAGED_BY_POLICY",
                "blocking",
                f"{name} is set from the request policy",
                f"{name} is rendered from request_policy (or the test case) and must not also be passed natively.",
                f"Move {name} into request_policy so both sides receive the same requirement.",
                side=side,
                parameter=name,
            )
        if info.concept == "raw_passthrough":
            c.add(
                "RAW_PASSTHROUGH",
                "unverified",
                f"{name} sends fields the analyzer cannot inspect",
                f"Values in {name} are passed to the provider unchanged and were not checked.",
                f"Review the contents of {name} manually.",
                side=side,
                parameter=name,
            )
        if name == "tools" and isinstance(value, list):
            _check_hosted_tools(target, value, side, c)


def _check_hosted_tools(
    target: ModelTarget, tools: list[Any], side: Literal["source", "target"], c: _Collector
) -> None:
    for tool in tools:
        tool_type = tool.get("type") if isinstance(tool, dict) else None
        hosted = (target.provider == "openai" and tool_type in OPENAI_HOSTED_TOOL_TYPES) or (
            target.provider == "anthropic" and isinstance(tool_type, str) and re.search(r"_\d{8}$", tool_type)
        )
        if hosted:
            c.add(
                "HOSTED_TOOL",
                "adaptation",
                f"provider-hosted tool {tool_type}",
                f"{tool_type} runs on the provider's infrastructure and has no automatic counterpart on the "
                "other provider.",
                "Choose an equivalent hosted tool on the other side explicitly, or replace it with a function "
                "tool backed by deterministic fixtures for testing.",
                side=side,
                parameter="tools",
            )


def _present(target: ModelTarget, *names: str) -> list[str]:
    return [n for n in names if n in target.request_parameters]


def _check_concept_gaps(source: ModelTarget, target: ModelTarget, c: _Collector) -> None:
    sp, tp = source.provider, target.provider
    src = source.request_parameters

    # sampling
    sampling = _present(source, "temperature", "top_p", "top_k")
    if sampling:
        c.checked.append("sampling parameters")
        if tp == "anthropic":
            c.add(
                "SAMPLING_PARAMETERS_UNAVAILABLE",
                "adaptation",
                "sampling parameters have no target counterpart",
                f"The source sets {', '.join(sampling)}. The current Anthropic Messages API (2026-10-21) "
                "rejects temperature, top_p and top_k on every model, so the target samples with defaults.",
                "Drop the sampling parameters for the target and measure output variability with repetitions.",
                source=", ".join(f"{k}={src[k]!r}" for k in sampling),
                target="provider default sampling",
                parameter="temperature",
            )
        elif tp == "openai":
            supported = target.capabilities.supports_sampling_parameters
            if "top_k" in sampling:
                c.add(
                    "TOP_K_UNAVAILABLE",
                    "adaptation",
                    "top_k has no OpenAI counterpart",
                    "The Responses API has no top_k parameter.",
                    "Remove top_k for the target.",
                    parameter="top_k",
                )
            if supported is False:
                c.add(
                    "SAMPLING_PARAMETERS_UNSUPPORTED",
                    "adaptation",
                    "target model does not accept sampling parameters",
                    "The target capability profile declares that temperature/top_p are not accepted.",
                    "Remove temperature/top_p for the target.",
                    parameter="temperature",
                )
            elif supported is None and set(sampling) & {"temperature", "top_p"}:
                c.add(
                    "SAMPLING_SUPPORT_UNKNOWN",
                    "unverified",
                    "target support for temperature/top_p is not declared",
                    "Some OpenAI models (for example reasoning models) reject temperature or top_p.",
                    "Declare capabilities.supports_sampling_parameters for the target, or run a live smoke test.",
                    parameter="temperature",
                )
            if sp == "anthropic" and set(sampling) & {"temperature", "top_p"}:
                c.add(
                    "SAMPLING_SCALES_DIFFER",
                    "info",
                    "sampling values are not portable",
                    "Temperature and top_p values tuned for one provider do not produce the same distribution on "
                    "another.",
                    "Re-tune sampling on the target using repeated evaluations.",
                    parameter="temperature",
                )

    # reasoning
    reasoning_src = _present(source, "reasoning", "thinking") + (
        ["output_config.effort"]
        if isinstance(src.get("output_config"), dict) and "effort" in src["output_config"]
        else []
    )
    reasoning_tgt = _present(target, "reasoning", "thinking") + (
        ["output_config.effort"]
        if isinstance(target.request_parameters.get("output_config"), dict)
        and "effort" in target.request_parameters["output_config"]
        else []
    )
    if reasoning_src or reasoning_tgt:
        c.checked.append("reasoning controls")
    if reasoning_src and sp != tp:
        c.add(
            "REASONING_CONTROLS_DIFFER",
            "adaptation" if not reasoning_tgt else "info",
            "reasoning controls are provider-specific",
            f"The source configures {', '.join(reasoning_src)}. OpenAI 'reasoning.effort' and Anthropic "
            "'thinking' / 'output_config.effort' use different scales, defaults and token accounting.",
            "Set the target's reasoning configuration explicitly and compare quality, latency and output tokens.",
            source=", ".join(reasoning_src),
            target=", ".join(reasoning_tgt) or "provider default",
            parameter=reasoning_src[0],
        )

    # structured output passed natively
    native_format = (sp == "openai" and isinstance(src.get("text"), dict) and "format" in src["text"]) or (
        sp == "anthropic" and isinstance(src.get("output_config"), dict) and "format" in src["output_config"]
    )
    if native_format:
        c.add(
            "NATIVE_STRUCTURED_OUTPUT",
            "adaptation",
            "structured output is configured natively on the source",
            "The output schema is set inside provider-specific parameters, so it is not applied to the target.",
            "Declare the schema once in request_policy.output_schema so both sides render it.",
            side="source",
            parameter="text.format" if sp == "openai" else "output_config.format",
        )

    # provider-managed state and stored prompts
    state = _present(source, "previous_response_id", "conversation")
    if state and tp == "anthropic":
        c.add(
            "CONVERSATION_STATE_DIFFERENCE",
            "adaptation",
            "provider-managed conversation state",
            f"The source uses {', '.join(state)} (state kept by OpenAI). The Anthropic Messages API is stateless: "
            "the client sends the full history on every request.",
            "Rebuild conversation history client-side for the target and test it with scripted multi-turn cases.",
            source=", ".join(state),
            target="client-supplied messages",
            parameter=state[0],
        )
    if "prompt" in src and tp != sp:
        c.add(
            "STORED_PROMPT",
            "blocking",
            "the source uses a provider-stored prompt",
            "The prompt template lives in the OpenAI dashboard and cannot be sent to another provider.",
            "Export the prompt text into request_policy.instructions (or a prompt adaptation) and re-test.",
            side="source",
            parameter="prompt",
        )

    # stop sequences
    if "stop_sequences" in src and tp == "openai":
        c.add(
            "STOP_SEQUENCES_UNAVAILABLE",
            "blocking",
            "stop sequences have no Responses API counterpart",
            "The OpenAI Responses API has no stop-sequence parameter.",
            "Enforce stop conditions in application code, or restructure the output (for example with a schema).",
            source=f"stop_sequences={src['stop_sequences']!r}",
            target="none",
            parameter="stop_sequences",
        )

    # caching
    caching_src = _present(
        source, "prompt_cache_key", "prompt_cache_retention", "prompt_cache_options", "cache_control"
    )
    if caching_src and tp != sp:
        c.add(
            "PROMPT_CACHING_DIFFERENCE",
            "adaptation",
            "prompt caching works differently on the target",
            "OpenAI caches long prefixes automatically (prompt_cache_key steers routing); Anthropic caches only "
            "prefixes marked with cache_control. Cache pricing and minimum lengths differ.",
            "Configure caching for the target explicitly and compare cached and uncached traffic separately.",
            source=", ".join(caching_src),
            parameter=caching_src[0],
        )

    # other one-sided features
    one_sided = {
        "truncation": "automatic context truncation",
        "background": "background responses",
        "max_tool_calls": "a limit on hosted tool calls",
        "top_logprobs": "token log probabilities",
        "moderation": "request moderation settings",
        "include": "extra output inclusions",
        "speed": "fast output mode",
        "inference_geo": "inference geography",
        "container": "a code-execution container",
    }
    target_catalog = CATALOGS[tp]
    for name, label in one_sided.items():
        if name in src and name not in target_catalog:
            c.add(
                "FEATURE_WITHOUT_COUNTERPART",
                "adaptation",
                f"{name} has no counterpart on the target",
                f"The source uses {label} ({name}); the {_api_name(target)} has no parameter with that name.",
                f"Decide how the application handles {label} on the target and test that path.",
                source=name,
                target="none",
                parameter=name,
            )
    if "metadata" in src and sp != tp:
        c.add(
            "METADATA_SHAPE_DIFFERS",
            "adaptation",
            "request metadata has a different shape",
            "OpenAI metadata is a free-form string map; Anthropic metadata accepts only documented keys "
            "(such as user_id).",
            "Map the metadata explicitly for the target.",
            parameter="metadata",
        )
    if "service_tier" in src and sp != tp:
        c.add(
            "SERVICE_TIER_DIFFERS",
            "unverified",
            "service tiers are not equivalent",
            "Service tier names, availability and pricing differ between providers.",
            "Choose the target tier explicitly and record it in the pricing snapshot.",
            parameter="service_tier",
        )


# ------------------------------------------------------------------------------ request policy


def _output_limit(target: ModelTarget, policy: RequestPolicy) -> int | None:
    if policy.max_output_tokens is not None:
        return policy.max_output_tokens
    value = target.request_parameters.get("max_tokens" if target.provider == "anthropic" else "max_output_tokens")
    return value if isinstance(value, int) else None


def _check_policy_on(
    target: ModelTarget, side: Literal["source", "target"], policy: RequestPolicy, c: _Collector
) -> None:
    caps = target.capabilities
    limit = _output_limit(target, policy)
    if target.provider == "anthropic" and limit is None:
        c.add(
            "MAX_TOKENS_REQUIRED",
            "blocking",
            "Anthropic requires max_tokens",
            "The Messages API rejects requests without max_tokens, and none is configured.",
            "Set request_policy.max_output_tokens.",
            side=side,
            parameter="max_tokens",
        )
    if limit is not None and caps.max_output_tokens is not None and limit > caps.max_output_tokens:
        c.add(
            "OUTPUT_LIMIT_EXCEEDS_MODEL",
            "blocking",
            "output limit exceeds the declared model maximum",
            f"{limit} output tokens requested; the {side} capability profile declares {caps.max_output_tokens}.",
            "Lower request_policy.max_output_tokens or correct the capability profile.",
            side=side,
            parameter="max_output_tokens",
        )

    # tools
    for tool in policy.tools:
        if not re.match(TOOL_NAME_PATTERN, tool.name):
            c.add(
                "TOOL_NAME_INVALID",
                "blocking",
                f"tool name {tool.name!r} is not accepted",
                f"Both providers document tool names matching {TOOL_NAME_PATTERN}.",
                "Rename the tool.",
                side=side,
                parameter="tools",
            )
        analysis = analyze_schema(tool.parameters)
        if not analysis.valid:
            c.add(
                "TOOL_SCHEMA_INVALID",
                "blocking",
                f"tool {tool.name!r} has an invalid parameter schema",
                "; ".join(analysis.errors),
                "Fix the JSON Schema.",
                side=side,
                parameter="tools",
            )
        if analysis.root_type != "object":
            c.add(
                "TOOL_SCHEMA_ROOT",
                "blocking",
                f"tool {tool.name!r} parameters must be an object schema",
                "Both providers expect the tool parameter schema to describe a JSON object.",
                'Wrap the parameters in {"type": "object", "properties": {...}}.',
                side=side,
                parameter="tools",
            )
        if tool.strict:
            _strict_rules(f"tool {tool.name!r}", analysis, target, side, c)

    choice = policy.tool_choice
    forced = choice == "required" or isinstance(choice, NamedToolChoice)
    if policy.tools and forced:
        c.checked.append("forced tool choice")
        if target.provider == "anthropic":
            if caps.supports_forced_tool_choice is False:
                c.add(
                    "FORCED_TOOL_CHOICE_UNSUPPORTED",
                    "blocking",
                    "forced tool choice is not supported by this model",
                    "The capability profile declares that tool_choice 'any'/'tool' is rejected.",
                    "Use tool_choice 'auto' with strict tools and an instruction naming the tool, or use "
                    "structured output if the call only existed to obtain JSON.",
                    side=side,
                    parameter="tool_choice",
                )
            elif caps.supports_forced_tool_choice is None:
                c.add(
                    "FORCED_TOOL_CHOICE_UNVERIFIED",
                    "unverified",
                    "forced tool choice support is model-dependent",
                    "Some Claude models reject tool_choice {type: 'any'} and {type: 'tool'} with a 400 error.",
                    "Declare capabilities.supports_forced_tool_choice for this model, or run a live smoke test.",
                    side=side,
                    parameter="tool_choice",
                )
    if policy.tools and policy.parallel_tool_calls is False and target.provider == "anthropic":
        c.add(
            "PARALLEL_TOOL_CALLS_MAPPING",
            "info",
            "parallel tool calls are disabled differently",
            "OpenAI uses parallel_tool_calls=false; Anthropic uses tool_choice.disable_parallel_tool_use=true "
            "(the adapter renders it).",
            "No action needed; verify tool-call counts in the evaluation.",
            side=side,
            parameter="parallel_tool_calls",
        )

    # structured output
    if policy.output_schema is not None:
        c.checked.append("structured output")
        schema = policy.output_schema
        analysis = analyze_schema(schema.json_schema)
        if not analysis.valid:
            c.add(
                "OUTPUT_SCHEMA_INVALID",
                "blocking",
                "the output schema is not valid JSON Schema",
                "; ".join(analysis.errors),
                "Fix the schema before evaluating.",
                side="both",
                parameter="output_schema",
            )
        if schema.enforce_with_provider:
            if caps.supports_structured_output is False:
                c.add(
                    "STRUCTURED_OUTPUT_UNSUPPORTED",
                    "blocking",
                    "the model does not support provider-enforced structured output",
                    "The capability profile declares no structured-output support.",
                    "Set output_schema.enforce_with_provider=false to rely on prompt instructions plus validation, "
                    "or choose another model.",
                    side=side,
                    parameter="output_schema",
                )
            elif caps.supports_structured_output is None:
                c.add(
                    "STRUCTURED_OUTPUT_SUPPORT_UNKNOWN",
                    "unverified",
                    "structured-output support is not declared for this model",
                    f"The {_api_name(target)} supports JSON Schema output formats, but support varies by model.",
                    "Declare capabilities.supports_structured_output, or run a live smoke test.",
                    side=side,
                    parameter="output_schema",
                )
            if analysis.root_type != "object":
                c.add(
                    "OUTPUT_SCHEMA_ROOT",
                    "unverified",
                    "the output schema root is not an object",
                    "Provider structured-output modes are documented with object-rooted schemas.",
                    "Wrap the value in an object property.",
                    side=side,
                    parameter="output_schema",
                )
            if schema.strict:
                _strict_rules("output schema", analysis, target, side, c)

    if policy.conversation_state == "provider_managed":
        if target.provider == "anthropic" and caps.supports_provider_managed_state is not True:
            c.add(
                "PROVIDER_STATE_UNAVAILABLE",
                "adaptation",
                "provider-managed conversation state",
                "The Anthropic Messages API expects the client to send the full conversation history.",
                "Keep conversation history in the application and test it with scripted multi-turn cases.",
                side=side,
                parameter="conversation_state",
            )
    if policy.streaming:
        c.add(
            "STREAMING_NOT_EXERCISED",
            "info",
            "streaming formats differ and are not exercised",
            "Both APIs stream, with different event types. Version 0.1.0 evaluates non-streamed requests, so "
            "time to first token is not measured.",
            "Test streaming parsers separately.",
            side=side,
            parameter="stream",
        )
    if policy.prompt_caching == "automatic" and target.provider == "anthropic":
        c.add(
            "PROMPT_CACHING_EXPLICIT",
            "adaptation",
            "Anthropic caching must be requested",
            "Anthropic caches only prefixes marked with cache_control (top-level or per block).",
            "Add cache_control to the target request_parameters if caching matters for cost or latency.",
            side=side,
            parameter="cache_control",
        )


def _strict_rules(
    label: str, analysis: Any, target: ModelTarget, side: Literal["source", "target"], c: _Collector
) -> None:
    if analysis.objects_without_additional_properties_false:
        c.add(
            "STRICT_SCHEMA_OPEN_OBJECTS",
            "blocking",
            f"{label}: strict mode needs additionalProperties: false",
            "Objects without additionalProperties: false at: "
            + ", ".join(analysis.objects_without_additional_properties_false[:10]),
            "Add additionalProperties: false to every object.",
            side=side,
            parameter="schema",
        )
    if target.provider == "openai" and analysis.properties_not_required:
        c.add(
            "STRICT_SCHEMA_OPTIONAL_FIELDS",
            "blocking",
            f"{label}: OpenAI strict mode requires every property to be required",
            "Properties not listed in 'required': " + ", ".join(analysis.properties_not_required[:10]),
            "List every property in 'required' and express optional values with a null type.",
            side=side,
            parameter="schema",
        )
    if analysis.constraint_keywords:
        c.add(
            "SCHEMA_CONSTRAINTS_UNVERIFIED",
            "unverified",
            f"{label}: value constraints may not be enforced by the provider",
            "Uses " + ", ".join(analysis.constraint_keywords) + ". Provider-side enforcement supports a "
            "subset of JSON Schema that this package does not assume.",
            "Keep application-side validation of these constraints (the evaluator validates them).",
            side=side,
            parameter="schema",
        )


def _structured_output_difference(
    source: ModelTarget, target: ModelTarget, policy: RequestPolicy, c: _Collector
) -> None:
    if policy.output_schema is None or source.provider == target.provider:
        return
    labels = {
        "openai": "OpenAI Responses JSON Schema output (text.format)",
        "anthropic": "Anthropic Messages structured output (output_config.format)",
    }
    c.add(
        "STRUCTURED_OUTPUT_DIFFERENCE",
        "unverified",
        "structured output is enforced by different mechanisms",
        "Both configurations express a JSON Schema requirement, but supported schema constraints and failure "
        "modes (refusals, truncation) may differ.",
        "Run structured-output conformance tests before migration approval.",
        side="both",
        source=labels[source.provider],
        target=labels[target.provider],
        parameter="output_schema",
    )


# ------------------------------------------------------------------------------------ entry point


def _status(issues: list[CompatibilityIssue]) -> CompatibilityStatus:
    worst = max((_RANK[i.severity] for i in issues), default=0)
    return {
        3: CompatibilityStatus.INCOMPATIBLE,
        2: CompatibilityStatus.REQUIRES_ADAPTATION,
        1: CompatibilityStatus.UNKNOWN,
        0: CompatibilityStatus.COMPATIBLE,
    }[worst]


def check_compatibility(
    source_config: ModelTarget | MigrationConfig | None = None,
    target_config: ModelTarget | None = None,
    *,
    config: MigrationConfig | None = None,
    request_policy: RequestPolicy | None = None,
) -> CompatibilityReport:
    """Analyze a source and target configuration. Runs offline; makes no network calls."""
    if isinstance(source_config, MigrationConfig):
        config, source_config = source_config, None
    if config is not None:
        source_config, target_config = config.source, config.target
        request_policy = request_policy or config.request_policy
    if source_config is None or target_config is None:
        raise TypeError("pass source_config and target_config, or config=MigrationConfig(...)")
    policy = request_policy or RequestPolicy()
    c = _Collector()
    c.checked += ["native parameters", "output limits", "tool definitions", "instructions"]
    _check_native_parameters(source_config, "source", c)
    _check_native_parameters(target_config, "target", c)
    _check_concept_gaps(source_config, target_config, c)
    _check_policy_on(source_config, "source", policy, c)
    _check_policy_on(target_config, "target", policy, c)
    _structured_output_difference(source_config, target_config, policy, c)
    if policy.instructions and source_config.provider != target_config.provider:
        c.add(
            "INSTRUCTION_CHANNEL_DIFFERS",
            "info",
            "instructions use a different channel",
            "OpenAI receives them as 'instructions' and Anthropic as 'system'. The providers do not document "
            "identical precedence between these and user content.",
            "Evaluate instruction adherence on the target with representative cases.",
            side="both",
            source="instructions" if source_config.provider == "openai" else "system",
            target="instructions" if target_config.provider == "openai" else "system",
            parameter="instructions",
        )
    if config is not None and config.prompt_adapter is not None:
        c.add(
            "PROMPT_ADAPTATION_IN_USE",
            "info",
            f"target uses prompt adaptation {config.prompt_adapter.id}@{config.prompt_adapter.version}",
            "The target receives adapted instructions; results reflect the adaptation, not the original prompt.",
            "Keep a baseline run with the original prompt for comparison.",
            side="target",
            parameter="instructions",
        )
    # de-duplicate identical findings reported for both sides
    unique: dict[tuple[str, str, str | None, str], CompatibilityIssue] = {}
    for issue in c.issues:
        unique.setdefault((issue.code, issue.side, issue.parameter, issue.finding), issue)
    issues = list(unique.values())
    return CompatibilityReport(
        status=_status(issues),
        source=source_config.label,
        target=target_config.label,
        issues=issues,
        checked=sorted(set(c.checked)),
    )
