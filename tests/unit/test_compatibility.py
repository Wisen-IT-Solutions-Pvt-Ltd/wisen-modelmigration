"""Request compatibility analysis and prompt assessment."""

from __future__ import annotations

import pytest
from helpers import config

from wisen_modelmigration import (
    CapabilityProfile,
    CompatibilityStatus,
    ModelTarget,
    NamedToolChoice,
    OutputSchema,
    RequestPolicy,
    ToolDefinition,
    analyze_schema,
    assess_prompt_migration,
    check_compatibility,
    compare_tool_definitions,
)

STRICT_SCHEMA = {
    "type": "object",
    "properties": {"a": {"type": "string"}},
    "required": ["a"],
    "additionalProperties": False,
}


def codes(report) -> set[str]:  # type: ignore[no-untyped-def]
    return {i.code for i in report.issues}


def oa(**kw) -> ModelTarget:  # type: ignore[no-untyped-def]
    return ModelTarget(provider="openai", model="m1", **kw)


def an(**kw) -> ModelTarget:  # type: ignore[no-untyped-def]
    return ModelTarget(provider="anthropic", model="m2", **kw)


def test_minimal_same_provider_is_compatible() -> None:
    report = check_compatibility(oa(), oa(), request_policy=RequestPolicy(max_output_tokens=100))
    assert report.status == CompatibilityStatus.COMPATIBLE
    assert "does not guarantee" in report.disclaimer


def test_anthropic_requires_max_tokens() -> None:
    report = check_compatibility(oa(), an(), request_policy=RequestPolicy())
    assert report.status == CompatibilityStatus.INCOMPATIBLE
    assert "MAX_TOKENS_REQUIRED" in codes(report)


def test_sampling_parameters_to_claude_require_adaptation() -> None:
    report = check_compatibility(
        oa(request_parameters={"temperature": 0.2}), an(), request_policy=RequestPolicy(max_output_tokens=10)
    )
    assert report.status == CompatibilityStatus.REQUIRES_ADAPTATION
    issue = next(i for i in report.issues if i.code == "SAMPLING_PARAMETERS_UNAVAILABLE")
    assert "temperature=0.2" in (issue.source or "")
    assert report.recommendations


def test_removed_anthropic_parameter_is_blocking() -> None:
    report = check_compatibility(
        an(request_parameters={"top_k": 5}), oa(), request_policy=RequestPolicy(max_output_tokens=10)
    )
    assert "PARAMETER_REMOVED" in codes(report)
    assert report.status == CompatibilityStatus.INCOMPATIBLE


def test_sampling_support_unknown_for_openai_target() -> None:
    report2 = check_compatibility(
        oa(request_parameters={"temperature": 0.5}), oa(), request_policy=RequestPolicy(max_output_tokens=10)
    )
    assert "SAMPLING_SUPPORT_UNKNOWN" in codes(report2)
    report3 = check_compatibility(
        oa(request_parameters={"temperature": 0.5}),
        oa(capabilities=CapabilityProfile(supports_sampling_parameters=False)),
        request_policy=RequestPolicy(max_output_tokens=10),
    )
    assert "SAMPLING_PARAMETERS_UNSUPPORTED" in codes(report3)


def test_unlisted_and_policy_managed_parameters() -> None:
    report = check_compatibility(
        oa(request_parameters={"tempurature": 1, "instructions": "x"}), oa(), request_policy=RequestPolicy()
    )
    assert {"UNLISTED_PARAMETER", "PARAMETER_MANAGED_BY_POLICY"} <= codes(report)


def test_provider_state_and_stored_prompt() -> None:
    report = check_compatibility(
        oa(request_parameters={"previous_response_id": "resp_1", "prompt": {"id": "pmpt_1"}}),
        an(),
        request_policy=RequestPolicy(max_output_tokens=10),
    )
    assert {"CONVERSATION_STATE_DIFFERENCE", "STORED_PROMPT"} <= codes(report)
    assert report.status == CompatibilityStatus.INCOMPATIBLE


def test_stop_sequences_have_no_responses_counterpart() -> None:
    report = check_compatibility(
        an(request_parameters={"stop_sequences": ["END"]}), oa(), request_policy=RequestPolicy(max_output_tokens=10)
    )
    assert "STOP_SEQUENCES_UNAVAILABLE" in codes(report)


def test_reasoning_controls_are_not_translated() -> None:
    report = check_compatibility(
        oa(request_parameters={"reasoning": {"effort": "high"}}),
        an(),
        request_policy=RequestPolicy(max_output_tokens=10),
    )
    issue = next(i for i in report.issues if i.code == "REASONING_CONTROLS_DIFFER")
    assert issue.severity == "adaptation"


def test_forced_tool_choice_on_claude_is_unverified_or_blocking() -> None:
    tool = ToolDefinition(name="lookup", parameters={"type": "object", "properties": {}})
    policy = RequestPolicy(tools=[tool], tool_choice=NamedToolChoice(name="lookup"), max_output_tokens=10)
    unknown = check_compatibility(oa(), an(), request_policy=policy)
    assert "FORCED_TOOL_CHOICE_UNVERIFIED" in codes(unknown)
    blocked = check_compatibility(
        oa(), an(capabilities=CapabilityProfile(supports_forced_tool_choice=False)), request_policy=policy
    )
    assert "FORCED_TOOL_CHOICE_UNSUPPORTED" in codes(blocked)
    assert blocked.status == CompatibilityStatus.INCOMPATIBLE


def test_tool_definition_checks() -> None:
    bad = RequestPolicy(
        tools=[ToolDefinition(name="bad name!", parameters={"type": "array"}, strict=True)], max_output_tokens=10
    )
    report = check_compatibility(oa(), an(), request_policy=bad)
    assert {"TOOL_NAME_INVALID", "TOOL_SCHEMA_ROOT"} <= codes(report)


def test_strict_schema_rules() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string", "pattern": "^x"}, "b": {"type": "integer"}},
        "required": ["a"],
    }
    policy = RequestPolicy(output_schema=OutputSchema(schema=schema), max_output_tokens=10)
    report = check_compatibility(oa(), an(), request_policy=policy)
    found = codes(report)
    assert {
        "STRICT_SCHEMA_OPEN_OBJECTS",
        "STRICT_SCHEMA_OPTIONAL_FIELDS",
        "SCHEMA_CONSTRAINTS_UNVERIFIED",
        "STRUCTURED_OUTPUT_DIFFERENCE",
    } <= found
    diff = next(i for i in report.issues if i.code == "STRUCTURED_OUTPUT_DIFFERENCE")
    assert "text.format" in (diff.source or "") and "output_config.format" in (diff.target or "")


def test_structured_output_capability_declared() -> None:
    policy = RequestPolicy(output_schema=OutputSchema(schema=STRICT_SCHEMA), max_output_tokens=10)
    caps = CapabilityProfile(supports_structured_output=True)
    report = check_compatibility(oa(capabilities=caps), an(capabilities=caps), request_policy=policy)
    assert "STRUCTURED_OUTPUT_SUPPORT_UNKNOWN" not in codes(report)
    no = check_compatibility(
        oa(capabilities=caps),
        an(capabilities=CapabilityProfile(supports_structured_output=False)),
        request_policy=policy,
    )
    assert "STRUCTURED_OUTPUT_UNSUPPORTED" in codes(no)


def test_hosted_tools_and_beta_parameters() -> None:
    report = check_compatibility(
        oa(request_parameters={"tools": [{"type": "web_search"}]}),
        an(request_parameters={"betas": ["x"]}),
        request_policy=RequestPolicy(max_output_tokens=10),
    )
    assert {"HOSTED_TOOL", "BETA_PARAMETER", "PARAMETER_MANAGED_BY_POLICY"} <= codes(report)


def test_output_limit_vs_declared_maximum() -> None:
    report = check_compatibility(
        oa(),
        an(capabilities=CapabilityProfile(max_output_tokens=100)),
        request_policy=RequestPolicy(max_output_tokens=500),
    )
    assert "OUTPUT_LIMIT_EXCEEDS_MODEL" in codes(report)


def test_config_entry_point_and_prompt_adapter() -> None:
    cfg = config(prompt_adapter="claude-support-v1")
    report = check_compatibility(cfg)
    assert "PROMPT_ADAPTATION_IN_USE" in codes(report)
    assert cfg.prompt_adapter is not None and cfg.prompt_adapter.version == "unversioned"
    with pytest.raises(TypeError):
        check_compatibility()


def test_render_text_contains_findings() -> None:
    report = check_compatibility(
        oa(request_parameters={"temperature": 0.2}), an(), request_policy=RequestPolicy(max_output_tokens=10)
    )
    text = report.render_text()
    assert "SAMPLING_PARAMETERS_UNAVAILABLE" in text and "Recommendation:" in text


def test_analyze_schema() -> None:
    analysis = analyze_schema({"type": "object", "properties": {"a": {"type": "string", "minLength": 1}}})
    assert analysis.valid and analysis.constraint_keywords == ["minLength"]
    assert analysis.objects_without_additional_properties_false == ["$"]
    invalid = analyze_schema({"type": "nope"})
    assert not invalid.valid
    assert not analyze_schema("x").valid
    deep: dict = {"type": "object"}
    node = deep
    for _ in range(70):
        node["properties"] = {"x": {"type": "object"}}
        node = node["properties"]["x"]
    assert not analyze_schema(deep).valid


def test_prompt_assessment() -> None:
    tools = [ToolDefinition(name="get_order_status")]
    a = assess_prompt_migration(
        "Use get_order_status for orders.", "You are Claude. Answer orders.", target_provider="openai", tools=tools
    )
    found = {f.code for f in a.findings}
    assert {"INSTRUCTIONS_CHANGED", "TOOL_INSTRUCTIONS_NOT_CARRIED", "PROVIDER_SPECIFIC_WORDING"} <= found
    missing = assess_prompt_migration("x", None, target_provider="anthropic")
    assert {f.code for f in missing.findings} == {"INSTRUCTIONS_MISSING"}
    msgs = assess_prompt_migration(
        None,
        None,
        target_provider="anthropic",
        source_messages=[{"role": "user", "content": "a"}],
        target_messages=[{"role": "user", "content": "b"}],
    )
    assert {f.code for f in msgs.findings} == {"USER_MESSAGES_CHANGED"}


def test_tool_definition_diff() -> None:
    a = [
        ToolDefinition(
            name="t",
            parameters={
                "type": "object",
                "properties": {"x": {"type": "string"}, "y": {"type": "integer"}},
                "required": ["x"],
            },
        )
    ]
    b = [
        ToolDefinition(
            name="t", parameters={"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x", "z"]}
        ),
        ToolDefinition(name="new"),
    ]
    diff = compare_tool_definitions(a, b)
    kinds = {c.kind for c in diff.changes}
    assert {"property_type_changed", "property_removed", "required_added", "added_on_target"} <= kinds
    assert diff.breaking


def test_credentials_rejected_in_request_parameters() -> None:
    with pytest.raises(ValueError):
        ModelTarget(provider="openai", model="m", request_parameters={"api_key": "sk-123"})


def test_unsupported_api_family_rejected() -> None:
    with pytest.raises(ValueError):
        ModelTarget(provider="openai", model="m", api_family="chat_completions")
