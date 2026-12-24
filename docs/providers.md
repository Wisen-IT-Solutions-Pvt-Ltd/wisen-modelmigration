# Providers

| Provider | API | SDK (extra) | Checked against |
|---|---|---|---|
| OpenAI | Responses API (`client.responses.create`) | `openai>=2.0` (`[openai]`) | openai 3.76 |
| Anthropic | Messages API (`client.messages.create`, API version 2026-10-21) | `anthropic>=2.0` (`[anthropic]`) | anthropic 2.25 |

Model IDs are not built in. Declare what you know about a model in `ModelTarget.capabilities`
(`supports_structured_output`, `supports_forced_tool_choice`, `supports_sampling_parameters`,
`max_output_tokens`, ...). Undeclared capabilities are reported as `UNKNOWN`.

## Request rendering

| Requirement (`RequestPolicy`) | OpenAI Responses | Anthropic Messages |
|---|---|---|
| `instructions` | `instructions` | `system` |
| case input | `input` (string or items) | `messages` |
| case `context` | first `input_text` part of the last user message | first `text` block of the last user message |
| `max_output_tokens` | `max_output_tokens` (includes reasoning tokens) | `max_tokens` (required) |
| `tools` | `{"type": "function", "name", "parameters", "strict"}` | `{"name", "input_schema", "strict"}` |
| `tool_choice` auto / none / required / named | `"auto"` / `"none"` / `"required"` / `{"type": "function", "name"}` | `{"type": "auto"}` / `"none"` / `"any"` / `{"type": "tool", "name"}` |
| `parallel_tool_calls: false` | `parallel_tool_calls: false` | `tool_choice.disable_parallel_tool_use: true` |
| `output_schema` | `text.format = {"type": "json_schema", "name", "schema", "strict"}` | `output_config.format = {"type": "json_schema", "schema"}` |
| scripted `tool_call` / `tool_result` turns | `function_call` / `function_call_output` items | `tool_use` blocks (assistant) / `tool_result` blocks (user) |

Provider-native settings go in `ModelTarget.request_parameters` and are passed through unchanged
(`reasoning`, `thinking`, `output_config.effort`, `service_tier`, ...). A native key that
collides with a policy-managed key is a configuration error, never an override. The OpenAI
adapter sets `store: false` unless you set `store` yourself.

## Response normalization

**OpenAI.** `message` items give text (`output_text`) and refusals (`refusal`); `function_call`
items give tool calls (JSON `arguments`, `call_id`); `reasoning` items are counted and dropped.
Outcome from `status` and `incomplete_details.reason` (`max_output_tokens` -> truncated).

**Anthropic.** `text` blocks give text; `tool_use` blocks give tool calls (`id`, `input`);
`thinking` blocks are counted and dropped. Outcome from `stop_reason`: `end_turn`/`stop_sequence`
-> completed, `max_tokens`/`model_context_window_exceeded` -> truncated, `tool_use` ->
tool handoff, `refusal` -> refusal (with `stop_details.category`), `pause_turn` and
`schema_enforcement_failed` -> incomplete. Unknown values -> `unsupported_output`.

Tool rounds: when every call in a response matches a case fixture, the adapter appends the
assistant turn (Anthropic: the content blocks unchanged, thinking blocks included) and the tool
results, and the runner sends the next round.

## Errors

SDK exceptions are mapped by status code and class name, without importing the SDK: 401
authentication, 403 permission, 404 not found, 400/422 invalid request, 429 rate limit (with
`retry-after`), 529 overloaded, 5xx server, timeouts and connection errors. Retryable: rate limit,
timeout, connection, server, overloaded. Provider error messages are not propagated (they can
echo request content); only the class, status code and request ID are kept.

## Compatibility checks

| Code | Severity | Condition |
|---|---|---|
| `MAX_TOKENS_REQUIRED` | blocking | Anthropic side without an output limit |
| `PARAMETER_REMOVED` | blocking | `temperature`, `top_p`, `top_k`, `output_format` on Anthropic |
| `BETA_PARAMETER` | blocking | Anthropic beta-only parameters (`betas`, `fallbacks`, `thread`, ...) |
| `PARAMETER_MANAGED_BY_POLICY` | blocking | a native parameter that the policy renders |
| `STORED_PROMPT` | blocking | OpenAI `prompt` (dashboard-stored template) across providers |
| `STOP_SEQUENCES_UNAVAILABLE` | blocking | Anthropic `stop_sequences` to OpenAI |
| `TOOL_NAME_INVALID`, `TOOL_SCHEMA_INVALID`, `TOOL_SCHEMA_ROOT` | blocking | tool definitions both providers reject |
| `STRICT_SCHEMA_OPEN_OBJECTS`, `STRICT_SCHEMA_OPTIONAL_FIELDS` | blocking | strict-mode shape rules |
| `FORCED_TOOL_CHOICE_UNSUPPORTED` / `_UNVERIFIED` | blocking / unverified | forced tool choice on Claude models |
| `STRUCTURED_OUTPUT_UNSUPPORTED` / `_SUPPORT_UNKNOWN` | blocking / unverified | per declared capability |
| `OUTPUT_LIMIT_EXCEEDS_MODEL` | blocking | limit above the declared maximum |
| `SAMPLING_PARAMETERS_UNAVAILABLE` | adaptation | source sampling settings, Anthropic target |
| `REASONING_CONTROLS_DIFFER` | adaptation | `reasoning` vs `thinking` / `effort` |
| `CONVERSATION_STATE_DIFFERENCE`, `PROVIDER_STATE_UNAVAILABLE` | adaptation | provider-kept state to a stateless API |
| `PROMPT_CACHING_DIFFERENCE`, `PROMPT_CACHING_EXPLICIT` | adaptation | automatic vs `cache_control` caching |
| `HOSTED_TOOL` | adaptation | provider-executed tools |
| `FEATURE_WITHOUT_COUNTERPART`, `METADATA_SHAPE_DIFFERS` | adaptation | one-sided features |
| `NATIVE_STRUCTURED_OUTPUT` | adaptation | schema configured natively instead of in the policy |
| `STRUCTURED_OUTPUT_DIFFERENCE`, `SCHEMA_CONSTRAINTS_UNVERIFIED` | unverified | different enforcement, value constraints |
| `UNLISTED_PARAMETER`, `RAW_PASSTHROUGH`, `SAMPLING_SUPPORT_UNKNOWN`, `SERVICE_TIER_DIFFERS` | unverified | not checkable offline |
| `INSTRUCTION_CHANNEL_DIFFERS`, `PROMPT_ADAPTATION_IN_USE`, `STREAMING_NOT_EXERCISED`, `PARALLEL_TOOL_CALLS_MAPPING` | info | context for the reviewer |

The parameter catalog lives in `compatibility/catalog.py`; update it (and its `CATALOG_CHECKED`
note) when the SDKs add parameters.

## Not supported in 0.1.0

OpenAI Chat Completions, streaming, the Batch APIs, Anthropic beta endpoints, provider-hosted
tool execution, and other providers.
