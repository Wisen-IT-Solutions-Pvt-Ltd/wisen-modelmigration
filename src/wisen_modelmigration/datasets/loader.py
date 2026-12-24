"""Load datasets from JSON, JSON Lines, YAML or CSV.

* ``.json`` / ``.yaml`` / ``.yml`` - a dataset object (``{"name", "cases": [...]}``) or a bare
  list of cases.
* ``.jsonl`` - one case per line; the file name is the dataset name unless the first line is
  ``{"dataset": {"name": ..., "version": ...}}``.
* ``.csv`` - columns ``id``, ``input`` and optionally ``name``, ``context``,
  ``expected_output``, ``match``, ``expected_keywords`` and ``tags`` (``|``-separated),
  ``priority``, ``weight``. Assertions and tool expectations need JSON/YAML.

Files are parsed with safe loaders only; nothing in a dataset is executed.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError as PydanticValidationError

from ..exceptions import DatasetError
from ..models.datasets import MigrationDataset

MAX_DATASET_BYTES = 100 * 1024 * 1024
MAX_CASES = 100_000


def _errors(exc: PydanticValidationError, limit: int = 10) -> str:
    parts = []
    for err in exc.errors()[:limit]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('msg')}")
    return "; ".join(parts)


def dataset_from_obj(data: Any, *, default_name: str = "dataset") -> MigrationDataset:
    if isinstance(data, list):
        data = {"name": default_name, "cases": data}
    if not isinstance(data, dict):
        raise DatasetError("a dataset must be an object with 'cases' or a list of cases")
    data = {"name": default_name, **data}
    cases = data.get("cases")
    if isinstance(cases, list) and len(cases) > MAX_CASES:
        raise DatasetError(f"dataset has more than {MAX_CASES} cases")
    try:
        return MigrationDataset.model_validate(data)
    except PydanticValidationError as exc:
        raise DatasetError(f"invalid dataset: {_errors(exc)}") from None


def _split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split("|") if v.strip()]


def _from_csv(text: str, name: str) -> MigrationDataset:
    cases = []
    for row in csv.DictReader(io.StringIO(text)):
        case: dict[str, Any] = {"id": (row.get("id") or "").strip(), "input": row.get("input") or ""}
        for key in ("name", "context", "expected_output", "match", "priority"):
            if row.get(key):
                case[key] = row[key]
        if row.get("weight"):
            try:
                case["weight"] = float(row["weight"])
            except ValueError:
                raise DatasetError(f"case {case['id']}: weight must be a number") from None
        if row.get("expected_keywords"):
            case["expected_keywords"] = _split(row["expected_keywords"])
        if row.get("tags"):
            case["tags"] = _split(row["tags"])
        cases.append(case)
    return dataset_from_obj({"name": name, "cases": cases})


def load_dataset(path: str | Path) -> MigrationDataset:
    p = Path(path)
    if not p.is_file():
        raise DatasetError(f"dataset file not found: {p}")
    if p.stat().st_size > MAX_DATASET_BYTES:
        raise DatasetError(f"dataset file is larger than {MAX_DATASET_BYTES // (1024 * 1024)} MB")
    text = p.read_text(encoding="utf-8-sig")
    suffix = p.suffix.lower()
    try:
        if suffix == ".json":
            return dataset_from_obj(json.loads(text), default_name=p.stem)
        if suffix in (".yaml", ".yml"):
            return dataset_from_obj(yaml.safe_load(text), default_name=p.stem)
        if suffix == ".jsonl":
            header: dict[str, Any] = {"name": p.stem}
            cases: list[Any] = []
            for number, line in enumerate(text.splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise DatasetError(f"line {number}: invalid JSON ({exc.msg})") from None
                if isinstance(item, dict) and "dataset" in item and not cases:
                    header.update(item["dataset"])
                    continue
                cases.append(item)
            return dataset_from_obj({**header, "cases": cases}, default_name=p.stem)
        if suffix == ".csv":
            return _from_csv(text, p.stem)
    except (ValueError, yaml.YAMLError) as exc:
        if isinstance(exc, DatasetError):
            raise
        raise DatasetError(f"cannot parse {p.name}: {exc}") from None
    raise DatasetError(f"unsupported dataset format {suffix!r} (use .json, .jsonl, .yaml or .csv)")


def save_dataset(dataset: MigrationDataset, path: str | Path) -> None:
    p = Path(path)
    if p.suffix.lower() == ".jsonl":
        lines = [json.dumps({"dataset": {"name": dataset.name, "version": dataset.version}})]
        lines += [c.model_dump_json(exclude_defaults=True) for c in dataset.cases]
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        p.write_text(dataset.model_dump_json(indent=2, exclude_defaults=True), encoding="utf-8")
