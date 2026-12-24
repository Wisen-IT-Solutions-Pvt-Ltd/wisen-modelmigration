"""Durable request checkpoints.

A checkpoint stores every completed provider response, keyed by run, case, side and
repetition. When a run is resumed (or a background job is retried), responses that are
already in the checkpoint are reused instead of being requested - and paid for - again.

A request that was *started* but never completed (for example the process crashed while it
was in flight) has unknown billing status. On resume it is requested again, and the run
records ``possibly_billed_twice`` for it so the estimate stays honest.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Protocol

from ..models.responses import NormalizedResponse


def request_key(case_id: str, side: str, repetition: int) -> str:
    return f"{case_id}|{side}|{repetition}"


class Checkpoint(Protocol):
    def get(self, key: str) -> tuple[NormalizedResponse, dict[str, Any] | None] | None: ...

    def started(self, key: str) -> bool: ...

    def mark_started(self, key: str) -> None: ...

    def put(self, key: str, response: NormalizedResponse, recording: dict[str, Any] | None = None) -> None: ...


class MemoryCheckpoint:
    def __init__(self) -> None:
        self._done: dict[str, tuple[NormalizedResponse, dict[str, Any] | None]] = {}
        self._started: set[str] = set()
        self._lock = threading.Lock()

    def get(self, key: str) -> tuple[NormalizedResponse, dict[str, Any] | None] | None:
        with self._lock:
            return self._done.get(key)

    def started(self, key: str) -> bool:
        with self._lock:
            return key in self._started

    def mark_started(self, key: str) -> None:
        with self._lock:
            self._started.add(key)

    def put(self, key: str, response: NormalizedResponse, recording: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._done[key] = (response, recording)


class JsonlCheckpoint(MemoryCheckpoint):
    """Append-only JSON Lines file. Safe to resume after a crash (a torn last line is ignored)."""

    def __init__(self, path: str | Path) -> None:
        super().__init__()
        self.path = Path(path)
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("event") == "started":
                    self._started.add(record["key"])
                elif record.get("event") == "done":
                    self._done[record["key"]] = (
                        NormalizedResponse.model_validate(record["response"]),
                        record.get("recording"),
                    )

    def _append(self, record: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            fh.flush()

    def mark_started(self, key: str) -> None:
        super().mark_started(key)
        with self._lock:
            self._append({"event": "started", "key": key})

    def put(self, key: str, response: NormalizedResponse, recording: dict[str, Any] | None = None) -> None:
        super().put(key, response, recording)
        with self._lock:
            self._append(
                {"event": "done", "key": key, "response": response.model_dump(mode="json"), "recording": recording}
            )
