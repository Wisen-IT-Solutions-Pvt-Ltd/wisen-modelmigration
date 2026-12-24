"""Migration project files (``migration.yaml`` / ``migration.json``).

A project file holds a :class:`MigrationConfig` plus file references, resolved relative to the
project file::

    name: support-model-upgrade
    source: {provider: openai, model: my-current-model}
    target: {provider: anthropic, model: my-candidate-model}
    request_policy: {instructions: "...", max_output_tokens: 800}
    dataset: datasets/support.jsonl          # path
    recordings: recordings/support.json      # path (offline mode)
    pricing: pricing.yaml                    # path or inline PricingSnapshot
    policy: policy.yaml                      # path or inline MigrationPolicy

Credentials never belong in this file; they are read from the environment.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError as PydanticValidationError

from .exceptions import ConfigurationError
from .metrics.pricing import PricingSnapshot
from .models.configuration import MigrationConfig
from .models.policies import MigrationPolicy
from .secrets_scan import find_secrets

_REFERENCE_KEYS = ("dataset", "recordings", "pricing", "policy")


def read_structured(path: Path) -> Any:
    if not path.is_file():
        raise ConfigurationError(f"file not found: {path}")
    text = path.read_text(encoding="utf-8-sig")
    try:
        if path.suffix.lower() in (".yaml", ".yml"):
            return yaml.safe_load(text)
        return json.loads(text)
    except (ValueError, yaml.YAMLError) as exc:
        raise ConfigurationError(f"cannot parse {path.name}: {exc}") from None


def _errors(exc: PydanticValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg')}" for e in exc.errors()[:10])


@dataclass
class MigrationProject:
    config: MigrationConfig
    base_dir: Path
    dataset_path: Path | None
    recordings_path: Path | None
    source_file: Path | None = None


def _resolve(base: Path, value: Any) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigurationError("file references must be strings")
    return (base / value).resolve()


def load_project(path: str | Path) -> MigrationProject:
    file = Path(path).resolve()
    data = read_structured(file)
    if not isinstance(data, dict):
        raise ConfigurationError("a migration file must contain an object")
    secrets = find_secrets(data)
    if secrets:
        raise ConfigurationError(f"credentials must not be stored in configuration files (found: {', '.join(secrets)})")
    base = file.parent
    refs = {k: data.pop(k, None) for k in _REFERENCE_KEYS}
    pricing = refs["pricing"]
    if isinstance(pricing, str):
        pricing = read_structured(_resolve(base, pricing))  # type: ignore[arg-type]
    policy = refs["policy"]
    if isinstance(policy, str):
        policy = read_structured(_resolve(base, policy))  # type: ignore[arg-type]
    if pricing is not None:
        data["pricing_snapshot"] = pricing
    if policy is not None:
        data["evaluation_policy"] = policy
    dataset = refs["dataset"]
    if isinstance(dataset, str):
        data.setdefault("dataset", dataset)
    try:
        config = MigrationConfig.model_validate(data)
    except PydanticValidationError as exc:
        raise ConfigurationError(f"invalid migration configuration: {_errors(exc)}") from None
    return MigrationProject(
        config=config,
        base_dir=base,
        dataset_path=_resolve(base, dataset),
        recordings_path=_resolve(base, refs["recordings"]),
        source_file=file,
    )


def load_policy(path: str | Path) -> MigrationPolicy:
    data = read_structured(Path(path))
    try:
        return MigrationPolicy.model_validate(data)
    except PydanticValidationError as exc:
        raise ConfigurationError(f"invalid policy: {_errors(exc)}") from None


def load_pricing(path: str | Path) -> PricingSnapshot:
    data = read_structured(Path(path))
    try:
        return PricingSnapshot.model_validate(data)
    except PydanticValidationError as exc:
        raise ConfigurationError(f"invalid pricing snapshot: {_errors(exc)}") from None
