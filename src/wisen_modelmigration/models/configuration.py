"""Provider-neutral migration configuration.

Two kinds of settings are kept apart on purpose:

* :class:`RequestPolicy` - what the *application* needs from a model (instructions, tools,
  a JSON Schema for the output, an output-token limit, ...). These concepts are rendered
  into each provider's native request by its adapter.
* :attr:`ModelTarget.request_parameters` - provider-native parameters passed through
  unchanged (``reasoning`` for OpenAI, ``thinking`` or ``output_config.effort`` for
  Anthropic, ...). They are never translated silently: the compatibility analyzer reports
  which of them have no counterpart on the other side.

Model identifiers are free-form strings. The package does not ship a list of models or
their capabilities; capabilities you know are declared in :class:`CapabilityProfile`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .._util import fingerprint

Provider = Literal["openai", "anthropic"]
PROVIDERS: tuple[str, ...] = ("openai", "anthropic")
DEFAULT_API_FAMILY = {"openai": "responses", "anthropic": "messages"}
SUPPORTED_API_FAMILIES = {"openai": ("responses",), "anthropic": ("messages",)}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolDefinition(_Model):
    """A function tool, described once and rendered per provider.

    ``parameters`` is a JSON Schema object. OpenAI receives it as ``parameters`` of a
    ``function`` tool, Anthropic as ``input_schema``.
    """

    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    strict: bool | None = None


class NamedToolChoice(_Model):
    name: str


ToolChoice = Literal["auto", "none", "required"] | NamedToolChoice


class OutputSchema(_Model):
    """A JSON Schema the application requires the final answer to satisfy."""

    name: str = Field(default="response", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    json_schema: dict[str, Any] = Field(alias="schema")
    description: str | None = None
    strict: bool = True
    enforce_with_provider: bool = True  # request the provider's structured-output feature

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RequestPolicy(_Model):
    """Application-level request requirements shared by source and target."""

    instructions: str | None = None
    tools: list[ToolDefinition] = Field(default_factory=list)
    tool_choice: ToolChoice = "auto"
    parallel_tool_calls: bool | None = None
    output_schema: OutputSchema | None = None
    max_output_tokens: int | None = Field(default=None, ge=1)
    streaming: bool = False
    conversation_state: Literal["client_history", "provider_managed"] = "client_history"
    prompt_caching: Literal["none", "automatic", "explicit"] = "none"
    max_tool_rounds: int = Field(default=4, ge=0, le=20)

    @model_validator(mode="after")
    def _tool_choice_names_a_tool(self) -> RequestPolicy:
        if isinstance(self.tool_choice, NamedToolChoice):
            if self.tool_choice.name not in {t.name for t in self.tools}:
                raise ValueError(f"tool_choice names unknown tool {self.tool_choice.name!r}")
        names = [t.name for t in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("tool names must be unique")
        return self


class PromptAdaptation(_Model):
    """An explicit, versioned target-specific prompt change (never generated automatically)."""

    id: str = Field(min_length=1, max_length=200)
    version: str = "unversioned"
    instructions: str | None = None
    notes: str | None = None


class CapabilityProfile(_Model):
    """What you know about a model's request surface. ``None`` means *unknown*.

    The compatibility analyzer reports a feature as ``UNKNOWN`` unless it is declared here
    or the provider's documented API makes the answer independent of the model.
    """

    supports_sampling_parameters: bool | None = None
    supports_forced_tool_choice: bool | None = None
    supports_structured_output: bool | None = None
    supports_strict_tools: bool | None = None
    supports_parallel_tool_calls: bool | None = None
    supports_reasoning_controls: bool | None = None
    supports_streaming: bool | None = None
    supports_provider_managed_state: bool | None = None
    supports_prompt_caching: bool | None = None
    max_output_tokens: int | None = Field(default=None, ge=1)
    context_window: int | None = Field(default=None, ge=1)
    notes: str | None = None


class ModelTarget(_Model):
    provider: Provider
    model: str = Field(min_length=1, max_length=200)
    api_family: str | None = None
    request_parameters: dict[str, Any] = Field(default_factory=dict)
    timeout: float = Field(default=120.0, gt=0, le=3600)
    max_retries: int = Field(default=2, ge=0, le=10)
    capabilities: CapabilityProfile = Field(default_factory=CapabilityProfile)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _api_family(self) -> ModelTarget:
        if self.api_family is None:
            self.api_family = DEFAULT_API_FAMILY[self.provider]
        if self.api_family not in SUPPORTED_API_FAMILIES[self.provider]:
            supported = ", ".join(SUPPORTED_API_FAMILIES[self.provider])
            raise ValueError(f"{self.provider} api_family must be one of: {supported}")
        return self

    @field_validator("request_parameters")
    @classmethod
    def _no_credentials(cls, value: dict[str, Any]) -> dict[str, Any]:
        from ..secrets_scan import find_secrets

        hits = find_secrets(value)
        if hits:
            raise ValueError(
                f"credentials must not be placed in request_parameters ({', '.join(hits[:3])}); "
                "use environment variables"
            )
        return value

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


class ExecutionLimits(_Model):
    """Safety limits for live evaluation. Offline evaluation ignores the spending fields."""

    max_requests: int | None = Field(default=None, ge=1)
    budget_usd: Decimal | None = Field(default=None, ge=0)
    max_total_tokens: int | None = Field(default=None, ge=1)
    concurrency: int = Field(default=2, ge=1, le=64)
    requests_per_minute: dict[str, int] = Field(default_factory=dict)
    retry_budget: int = Field(default=20, ge=0, le=10_000)
    circuit_breaker_threshold: int = Field(default=5, ge=1, le=1000)
    order: Literal["source_first", "target_first", "alternating", "randomized"] = "alternating"
    seed: int | None = None
    repetitions: int = Field(default=1, ge=1, le=100)
    require_pricing_for_budget: bool = True
    max_input_chars_per_case: int = Field(default=200_000, ge=1)


def _coerce_adapter(value: Any) -> Any:
    if isinstance(value, str):
        return {"id": value}
    return value


class MigrationConfig(_Model):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    source: ModelTarget
    target: ModelTarget
    dataset: str | None = None
    evaluation_policy: Any | None = None  # MigrationPolicy (typed lazily to avoid a cycle)
    request_policy: RequestPolicy = Field(default_factory=RequestPolicy)
    execution_limits: ExecutionLimits = Field(default_factory=ExecutionLimits)
    pricing_snapshot: Any | None = None  # PricingSnapshot
    prompt_adapter: PromptAdaptation | None = None
    version: str = "1"
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("prompt_adapter", mode="before")
    @classmethod
    def _adapter(cls, value: Any) -> Any:
        return _coerce_adapter(value)

    @field_validator("evaluation_policy", mode="before")
    @classmethod
    def _policy(cls, value: Any) -> Any:
        if value is None:
            return None
        from .policies import MigrationPolicy

        return value if isinstance(value, MigrationPolicy) else MigrationPolicy.model_validate(value)

    @field_validator("pricing_snapshot", mode="before")
    @classmethod
    def _pricing(cls, value: Any) -> Any:
        if value is None:
            return None
        from ..metrics.pricing import PricingSnapshot

        return value if isinstance(value, PricingSnapshot) else PricingSnapshot.model_validate(value)

    @property
    def migration_kind(self) -> str:
        return f"{self.source.provider}->{self.target.provider}"

    def target_instructions(self) -> str | None:
        if self.prompt_adapter is not None and self.prompt_adapter.instructions is not None:
            return self.prompt_adapter.instructions
        return self.request_policy.instructions

    def fingerprint(self) -> str:
        """Fingerprint of everything that changes what is sent or how it is judged."""
        data = self.model_dump(mode="json", exclude={"description", "metadata"})
        return fingerprint(data)
