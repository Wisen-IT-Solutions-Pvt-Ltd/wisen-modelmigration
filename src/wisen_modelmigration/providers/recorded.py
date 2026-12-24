"""Recorded provider responses for offline evaluation.

File format (JSON)::

    {
      "format": "wisen-modelmigration.recordings",
      "version": 1,
      "entries": [
        {"case_id": "case-001", "side": "source", "repetition": 0,
         "provider": "openai", "model": "...", "latency_ms": 812.5, "attempts": 1,
         "request_id": "req_...", "rounds": [ { ...raw Responses API object... } ]},
        {"case_id": "case-002", "side": "target", "repetition": 0,
         "provider": "anthropic", "error": {"kind": "rate_limit", "status_code": 429}}
      ]
    }

``rounds`` holds one raw provider response per tool round (``response`` is accepted for a
single round). Raw bodies are exactly what the provider returned, so offline evaluation
runs the same normalization code as live evaluation. Recordings are written only when you
ask for them (``record_to=``); they contain prompts and outputs - treat them as sensitive.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .._util import fingerprint, utcnow
from ..exceptions import ConfigurationError

FORMAT: Literal["wisen-modelmigration.recordings"] = "wisen-modelmigration.recordings"
MAX_RECORDING_BYTES = 512 * 1024 * 1024


class RecordedError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = "unknown"
    status_code: int | None = None
    message: str = "recorded provider error"
    retryable: bool = False


class RecordingEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    side: Literal["source", "target"]
    repetition: int = Field(default=0, ge=0)
    provider: str
    model: str | None = None
    latency_ms: float | None = Field(default=None, ge=0)
    round_latencies_ms: list[float] | None = None
    attempts: int = Field(default=1, ge=1)
    request_id: str | None = None
    recorded_at: datetime | None = None
    rounds: list[dict[str, Any]] = Field(default_factory=list)
    error: RecordedError | None = None

    @model_validator(mode="before")
    @classmethod
    def _single_response(cls, data: Any) -> Any:
        if isinstance(data, dict) and "response" in data:
            data = dict(data)
            data.setdefault("rounds", [data.pop("response")])
        return data

    @model_validator(mode="after")
    def _has_content(self) -> RecordingEntry:
        if not self.rounds and self.error is None:
            raise ValueError(f"recording for {self.case_id}/{self.side} has neither rounds nor error")
        return self


class RecordingSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["wisen-modelmigration.recordings"] = FORMAT
    version: Literal[1] = 1
    created_at: datetime | None = None
    description: str | None = None
    entries: list[RecordingEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> RecordingSet:
        seen: set[tuple[str, str, int]] = set()
        for e in self.entries:
            key = (e.case_id, e.side, e.repetition)
            if key in seen:
                raise ValueError(f"duplicate recording for {key}")
            seen.add(key)
        return self

    def get(self, case_id: str, side: str, repetition: int = 0) -> RecordingEntry | None:
        for e in self.entries:
            if e.case_id == case_id and e.side == side and e.repetition == repetition:
                return e
        return None

    def index(self) -> dict[tuple[str, str, int], RecordingEntry]:
        return {(e.case_id, e.side, e.repetition): e for e in self.entries}

    def fingerprint(self) -> str:
        return fingerprint([e.model_dump(mode="json", exclude={"recorded_at"}) for e in self.entries])

    @classmethod
    def load(cls, path: str | Path) -> RecordingSet:
        p = Path(path)
        if not p.is_file():
            raise ConfigurationError(f"recordings file not found: {p}")
        if p.stat().st_size > MAX_RECORDING_BYTES:
            raise ConfigurationError("recordings file is too large")
        text = p.read_text(encoding="utf-8")
        if p.suffix == ".jsonl":
            entries = [json.loads(line) for line in text.splitlines() if line.strip()]
            return cls(entries=[RecordingEntry.model_validate(e) for e in entries])
        data = json.loads(text)
        if isinstance(data, list):
            data = {"entries": data}
        return cls.model_validate(data)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")


class RecordingWriter:
    """Collects raw responses during a live run (opt-in)."""

    def __init__(self) -> None:
        self.entries: list[RecordingEntry] = []

    def add(self, entry: RecordingEntry) -> None:
        self.entries.append(entry)

    def to_set(self, description: str | None = None) -> RecordingSet:
        ordered = sorted(self.entries, key=lambda e: (e.case_id, e.side, e.repetition))
        return RecordingSet(created_at=utcnow(), description=description, entries=ordered)

    @staticmethod
    def merge(sets: Iterable[RecordingSet]) -> RecordingSet:
        entries: dict[tuple[str, str, int], RecordingEntry] = {}
        for s in sets:
            entries.update(s.index())
        return RecordingSet(entries=list(entries.values()))
