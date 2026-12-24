"""Provider adapter protocol and shared helpers.

An adapter has two halves:

* **Pure functions** that need no SDK and no network: building the native request from the
  request policy and a test case, normalizing a raw response (a JSON dict as returned by the
  provider), continuing a conversation with deterministic tool-fixture results, and
  normalizing errors. Offline evaluation of recorded responses uses only this half.
* **Transport** (``generate`` / ``agenerate``) using the official SDK, imported lazily. The
  SDK's own retries are disabled (``max_retries=0``) so that every attempt is counted and
  budgeted by the runner.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..exceptions import RETRYABLE_KINDS, ConfigurationError, ProviderError
from ..models.configuration import ModelTarget, RequestPolicy
from ..models.datasets import TestCase
from ..models.responses import NormalizedResponse, ProviderErrorInfo, Side, ToolCallRecord


@dataclass
class RawResult:
    """A provider response as a plain dict, plus transport metadata."""

    body: dict[str, Any]
    request_id: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class ModelProvider(Protocol):
    name: str

    def build_request(
        self, target: ModelTarget, policy: RequestPolicy, case: TestCase, *, instructions: str | None
    ) -> dict[str, Any]: ...

    def validate_request(self, request: dict[str, Any]) -> list[str]: ...

    def generate(self, target: ModelTarget, request: dict[str, Any]) -> RawResult: ...

    async def agenerate(self, target: ModelTarget, request: dict[str, Any]) -> RawResult: ...

    def normalize_response(
        self, raw: Mapping[str, Any], *, case_id: str, side: Side, repetition: int = 0, expects_json: bool = False
    ) -> NormalizedResponse: ...

    def continue_request(
        self, request: dict[str, Any], raw: Mapping[str, Any], results: list[tuple[ToolCallRecord, Any, bool]]
    ) -> dict[str, Any]: ...

    def normalize_error(self, exc: BaseException) -> ProviderError: ...


def to_plain(obj: Any) -> dict[str, Any]:
    """Convert an SDK response object (pydantic) or a mapping into a plain JSON dict."""
    if isinstance(obj, Mapping):
        return dict(obj)
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        data = dump(mode="json", exclude_none=True, by_alias=True)
        if isinstance(data, dict):
            return data
    raise ConfigurationError(f"cannot interpret provider response of type {type(obj).__name__}")


def parse_json_arguments(raw: Any) -> tuple[dict[str, Any] | None, bool]:
    if isinstance(raw, dict):
        return raw, True
    if not isinstance(raw, str):
        return None, False
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return None, False
    return (value, True) if isinstance(value, dict) else (None, False)


def parse_structured(text: str | None) -> tuple[Any, str | None]:
    if text is None or not text.strip():
        return None, "no text output to parse"
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc.msg} at position {exc.pos}"


def serialize_tool_result(result: Any) -> str:
    return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, sort_keys=True)


def error_info(exc: ProviderError) -> ProviderErrorInfo:
    return ProviderErrorInfo(
        kind=exc.kind,
        message=str(exc)[:500],
        status_code=exc.status_code,
        retryable=exc.retryable,
        request_id=exc.request_id,
    )


def _status_kind(status: int | None) -> str:
    if status is None:
        return "unknown"
    if status == 401:
        return "authentication"
    if status == 403:
        return "permission"
    if status == 404:
        return "not_found"
    if status == 429:
        return "rate_limit"
    if status == 529:
        return "overloaded"
    if status in (408, 504):
        return "timeout"
    if status >= 500:
        return "server"
    if 400 <= status < 500:
        return "invalid_request"
    return "unknown"


def normalize_sdk_error(exc: BaseException, provider: str) -> ProviderError:
    """Map an SDK exception to a ProviderError without importing the SDK."""
    if isinstance(exc, ProviderError):
        return exc
    name = type(exc).__name__
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        status = None
    if "Timeout" in name:
        kind = "timeout"
    elif "Connection" in name:
        kind = "connection"
    else:
        kind = _status_kind(status)
    retry_after: float | None = None
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is not None:
        try:
            value = headers.get("retry-after")
            retry_after = float(value) if value is not None else None
        except (TypeError, ValueError):
            retry_after = None
    request_id = getattr(exc, "request_id", None)
    # Only the exception class and status are exposed; provider messages can echo request content.
    message = f"{provider} {name}" + (f" (HTTP {status})" if status else "")
    return ProviderError(
        message,
        kind=kind,
        status_code=status,
        retryable=kind in RETRYABLE_KINDS,
        retry_after=retry_after,
        request_id=request_id if isinstance(request_id, str) else None,
    )


def merge_native(generated: dict[str, Any], native: Mapping[str, Any], provider: str) -> dict[str, Any]:
    """Add provider-native parameters. A key set by both is a configuration error, never an override."""
    out = dict(generated)
    for key, value in native.items():
        if key in out:
            if isinstance(out[key], dict) and isinstance(value, dict):
                clash = set(out[key]) & set(value)
                if clash:
                    raise ConfigurationError(
                        f"{provider} request_parameters.{key} sets {sorted(clash)} which the request policy also sets"
                    )
                out[key] = {**out[key], **value}
                continue
            raise ConfigurationError(f"{provider} request_parameters.{key} conflicts with the request policy")
        out[key] = value
    return out


class BaseAdapter(ABC):
    name: str = "base"

    def __init__(self) -> None:
        self._clients: dict[tuple[str, float], Any] = {}

    @abstractmethod
    def build_request(
        self, target: ModelTarget, policy: RequestPolicy, case: TestCase, *, instructions: str | None
    ) -> dict[str, Any]: ...

    def validate_request(self, request: dict[str, Any]) -> list[str]:
        return []

    @abstractmethod
    def normalize_response(
        self, raw: Mapping[str, Any], *, case_id: str, side: Side, repetition: int = 0, expects_json: bool = False
    ) -> NormalizedResponse: ...

    @abstractmethod
    def continue_request(
        self, request: dict[str, Any], raw: Mapping[str, Any], results: list[tuple[ToolCallRecord, Any, bool]]
    ) -> dict[str, Any]: ...

    def normalize_error(self, exc: BaseException) -> ProviderError:
        return normalize_sdk_error(exc, self.name)

    @abstractmethod
    def _make_client(self, target: ModelTarget, *, asynchronous: bool) -> Any: ...

    @abstractmethod
    def _call(self, client: Any, request: dict[str, Any]) -> Any: ...

    def client(self, target: ModelTarget, *, asynchronous: bool = False) -> Any:
        key = ("async" if asynchronous else "sync", target.timeout)
        if key not in self._clients:
            self._clients[key] = self._make_client(target, asynchronous=asynchronous)
        return self._clients[key]

    def generate(self, target: ModelTarget, request: dict[str, Any]) -> RawResult:
        client = self.client(target)
        try:
            response = self._call(client, request)
        except Exception as exc:  # noqa: BLE001 - normalized below
            raise self.normalize_error(exc) from None
        return RawResult(body=to_plain(response), request_id=getattr(response, "_request_id", None))

    async def agenerate(self, target: ModelTarget, request: dict[str, Any]) -> RawResult:
        client = self.client(target, asynchronous=True)
        try:
            response = await self._call(client, request)
        except Exception as exc:  # noqa: BLE001 - normalized below
            raise self.normalize_error(exc) from None
        return RawResult(body=to_plain(response), request_id=getattr(response, "_request_id", None))

    async def aclose(self) -> None:
        for client in self._clients.values():
            close = getattr(client, "close", None)
            if close is None:
                continue
            result = close()
            if hasattr(result, "__await__"):
                await result
        self._clients.clear()


def get_adapter(provider: str) -> BaseAdapter:
    if provider == "openai":
        from .openai import OpenAIResponsesAdapter

        return OpenAIResponsesAdapter()
    if provider == "anthropic":
        from .anthropic import AnthropicMessagesAdapter

        return AnthropicMessagesAdapter()
    from ..exceptions import UnsupportedProviderError

    raise UnsupportedProviderError(f"unsupported provider: {provider}")
