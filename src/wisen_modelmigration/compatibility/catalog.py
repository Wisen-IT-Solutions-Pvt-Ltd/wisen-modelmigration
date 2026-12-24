"""Documented request parameters of the two supported API families.

The lists come from the official SDK request signatures (``openai`` 3.x
``responses.create`` and ``anthropic`` 2.x ``messages.create``) checked when this release was
prepared. A parameter not listed here is reported as *unverified*, never silently dropped.

Each parameter is mapped to a *concept*. Parameters that share a concept are related, not
equivalent: the analyzer reports the semantic gap instead of translating them.
"""

from __future__ import annotations

from dataclasses import dataclass

CATALOG_CHECKED = "openai 3.76 (Responses API), anthropic 2.25 (Messages API, API version 2026-10-21)"


@dataclass(frozen=True)
class ParamInfo:
    concept: str
    managed_by_policy: bool = False  # set from RequestPolicy; must not also be passed natively
    note: str = ""


OPENAI_RESPONSES: dict[str, ParamInfo] = {
    "model": ParamInfo("model", True),
    "input": ParamInfo("input", True),
    "instructions": ParamInfo("instructions", True),
    "max_output_tokens": ParamInfo("output_limit", True),
    "tools": ParamInfo("tools", True),
    "tool_choice": ParamInfo("tool_choice", True),
    "parallel_tool_calls": ParamInfo("parallel_tool_calls", True),
    "stream": ParamInfo("streaming", True),
    "text": ParamInfo("text_config", note="text.format (structured output) and text.verbosity"),
    "temperature": ParamInfo("sampling"),
    "top_p": ParamInfo("sampling"),
    "top_logprobs": ParamInfo("logprobs"),
    "include": ParamInfo("include"),
    "reasoning": ParamInfo("reasoning"),
    "previous_response_id": ParamInfo("provider_state"),
    "conversation": ParamInfo("provider_state"),
    "store": ParamInfo("storage"),
    "storage_routing": ParamInfo("storage"),
    "prompt": ParamInfo("stored_prompt"),
    "prompt_cache_key": ParamInfo("prompt_caching"),
    "prompt_cache_retention": ParamInfo("prompt_caching"),
    "prompt_cache_options": ParamInfo("prompt_caching"),
    "truncation": ParamInfo("context_truncation"),
    "context_management": ParamInfo("context_management"),
    "background": ParamInfo("background"),
    "background_options": ParamInfo("background"),
    "service_tier": ParamInfo("service_tier"),
    "metadata": ParamInfo("metadata"),
    "user": ParamInfo("end_user_id"),
    "safety_identifier": ParamInfo("end_user_id"),
    "max_tool_calls": ParamInfo("tool_call_limit"),
    "moderation": ParamInfo("moderation"),
    "stream_options": ParamInfo("streaming"),
    "access_programs": ParamInfo("provider_program"),
    "image": ParamInfo("image_generation"),
    "extra_body": ParamInfo("raw_passthrough"),
    "extra_headers": ParamInfo("raw_passthrough"),
}

ANTHROPIC_MESSAGES: dict[str, ParamInfo] = {
    "model": ParamInfo("model", True),
    "messages": ParamInfo("input", True),
    "system": ParamInfo("instructions", True),
    "tools": ParamInfo("tools", True),
    "tool_choice": ParamInfo("tool_choice", True),
    "stream": ParamInfo("streaming", True),
    "max_tokens": ParamInfo("output_limit", note="required by the Messages API"),
    "output_config": ParamInfo("output_config", note="output_config.format (structured output) and .effort"),
    "thinking": ParamInfo("reasoning"),
    "stop_sequences": ParamInfo("stop_sequences"),
    "cache_control": ParamInfo("prompt_caching"),
    "metadata": ParamInfo("metadata"),
    "user_profile_id": ParamInfo("end_user_id"),
    "service_tier": ParamInfo("service_tier"),
    "speed": ParamInfo("speed"),
    "inference_geo": ParamInfo("inference_geo"),
    "container": ParamInfo("container"),
    "diagnostics": ParamInfo("diagnostics"),
    "workspace_id": ParamInfo("workspace"),
    "extra_body": ParamInfo("raw_passthrough"),
    "extra_headers": ParamInfo("raw_passthrough"),
}

# Parameters of older API versions that the current SDK no longer accepts.
ANTHROPIC_REMOVED: dict[str, str] = {
    "temperature": "removed in API version 2026-10-21 (anthropic SDK 2.x): any value returns a 400",
    "top_p": "removed in API version 2026-10-21 (anthropic SDK 2.x): any value returns a 400",
    "top_k": "removed in API version 2026-10-21 (anthropic SDK 2.x): any value returns a 400",
    "output_format": "deprecated; use output_config.format",
}

# Beta-only Anthropic parameters (client.beta.messages); the adapter uses the GA endpoint.
ANTHROPIC_BETA_ONLY = frozenset({"betas", "fallbacks", "context_management", "thread", "mcp_servers"})

CATALOGS: dict[str, dict[str, ParamInfo]] = {"openai": OPENAI_RESPONSES, "anthropic": ANTHROPIC_MESSAGES}

# Hosted (provider-executed) tool types that have no automatic counterpart on the other provider.
OPENAI_HOSTED_TOOL_TYPES = frozenset(
    {
        "web_search",
        "web_search_preview",
        "file_search",
        "code_interpreter",
        "computer_use_preview",
        "image_generation",
        "mcp",
        "local_shell",
        "shell",
        "apply_patch",
    }
)

# Function/tool names: both providers document ^[a-zA-Z0-9_-]{1,64}$.
TOOL_NAME_PATTERN = r"^[a-zA-Z0-9_-]{1,64}$"
