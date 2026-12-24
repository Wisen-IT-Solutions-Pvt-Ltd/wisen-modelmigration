"""Dataset model, loading, validation and fingerprints."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers import dataset

from wisen_modelmigration import (
    MigrationDataset,
    RequestPolicy,
    TestCase,
    ToolDefinition,
    load_dataset,
    register_assertion,
    save_dataset,
    validate_dataset,
)
from wisen_modelmigration.exceptions import DatasetError


def test_duplicate_ids_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        dataset({"id": "a", "input": "x"}, {"id": "a", "input": "y"})


@pytest.mark.parametrize(
    "case",
    [
        {"id": "bad id", "input": "x"},
        {"id": "a", "input": "   "},
        {"id": "a", "input": []},
        {"id": "a", "input": [{"role": "user"}]},
        {"id": "a", "input": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}]},
        {"id": "a", "input": "x", "expected_tool_calls": [{"name": "t"}], "expect_no_tool_calls": True},
        {"id": "a", "input": "x", "unknown_field": 1},
    ],
)
def test_invalid_cases_rejected(case: dict) -> None:
    with pytest.raises(ValueError):
        TestCase.model_validate(case)


def test_fingerprint_is_stable_and_content_sensitive() -> None:
    a = dataset({"id": "a", "input": "x", "expected_output": "y"})
    b = dataset({"id": "a", "input": "x", "expected_output": "y"})
    c = dataset({"id": "a", "input": "x", "expected_output": "z"})
    assert a.fingerprint() == b.fingerprint() != c.fingerprint()
    assert a.fingerprint().startswith("sha256:")


def test_assertion_params_collected() -> None:
    case = TestCase.model_validate(
        {"id": "a", "input": "x", "assertions": [{"type": "regex", "pattern": "^a", "critical": True}]}
    )
    assert case.assertions[0].params == {"pattern": "^a"}
    assert case.critical


def test_load_formats(tmp_path: Path) -> None:
    obj = {"name": "n", "version": "2", "cases": [{"id": "a", "input": "x"}]}
    (tmp_path / "d.json").write_text(json.dumps(obj))
    assert load_dataset(tmp_path / "d.json").version == "2"
    (tmp_path / "d.jsonl").write_text(
        '{"dataset": {"name": "j", "version": "3"}}\n{"id": "a", "input": "x"}\n\n{"id": "b", "input": "y"}\n'
    )
    ds = load_dataset(tmp_path / "d.jsonl")
    assert ds.name == "j" and ds.version == "3" and len(ds.cases) == 2
    (tmp_path / "d.yaml").write_text("- id: a\n  input: x\n")
    assert load_dataset(tmp_path / "d.yaml").name == "d"
    (tmp_path / "d.csv").write_text(
        "id,input,expected_output,expected_keywords,tags,priority,weight\na,hello,hi,x|y,t1|t2,high,2\n"
    )
    csv_ds = load_dataset(tmp_path / "d.csv")
    assert (
        csv_ds.cases[0].expected_keywords == ["x", "y"]
        and csv_ds.cases[0].tags == ["t1", "t2"]
        and csv_ds.cases[0].weight == 2
    )


def test_load_errors(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match="not found"):
        load_dataset(tmp_path / "missing.json")
    (tmp_path / "bad.jsonl").write_text('{"id": "a", "input": "x"}\n{broken\n')
    with pytest.raises(DatasetError, match="line 2"):
        load_dataset(tmp_path / "bad.jsonl")
    (tmp_path / "bad.txt").write_text("x")
    with pytest.raises(DatasetError, match="unsupported"):
        load_dataset(tmp_path / "bad.txt")
    (tmp_path / "invalid.json").write_text('{"cases": [{"id": "a"}]}')
    with pytest.raises(DatasetError, match="invalid dataset"):
        load_dataset(tmp_path / "invalid.json")
    (tmp_path / "evil.yaml").write_text("!!python/object/apply:os.system ['echo hacked']\n")
    with pytest.raises(DatasetError):
        load_dataset(tmp_path / "evil.yaml")


def test_save_round_trip(tmp_path: Path) -> None:
    ds = dataset({"id": "a", "input": "x", "tags": ["t"]})
    save_dataset(ds, tmp_path / "out.jsonl")
    save_dataset(ds, tmp_path / "out.json")
    assert load_dataset(tmp_path / "out.jsonl").fingerprint() == ds.fingerprint()
    assert load_dataset(tmp_path / "out.json").fingerprint() == ds.fingerprint()


def test_validator_errors_and_warnings() -> None:
    policy = RequestPolicy(tools=[ToolDefinition(name="known")])
    ds = dataset(
        {"id": "a", "input": "x"},
        {"id": "b", "input": "x", "expected_tool_calls": [{"name": "unknown"}]},
        {"id": "c", "input": "x", "assertions": [{"type": "regex", "pattern": "(a+)+$"}]},
        {"id": "d", "input": "x", "assertions": [{"type": "custom", "name": "nope", "code": "import os"}]},
        {"id": "e", "input": "x", "expected_schema": {"type": "wrong"}},
        {"id": "f", "input": "x", "assertions": [{"type": "no_such_type"}]},
        {"id": "g", "input": "x", "priority": "critical"},
        {"id": "h", "input": [{"role": "user", "content": "x"}, {"role": "tool_result", "call_id": "zz"}]},
    )
    problems = validate_dataset(ds, policy)
    errors = {(p.case_id, p.message.split(":")[0]) for p in problems if p.severity == "error"}
    warn_ids = {p.case_id for p in problems if p.severity == "warning"}
    assert "a" in warn_ids
    error_ids = {cid for cid, _ in errors}
    assert {"b", "c", "d", "e", "f", "g", "h"} <= error_ids


def test_registered_custom_assertion_is_valid() -> None:
    register_assertion("mine", lambda response, case: True)
    ds = dataset({"id": "a", "input": "x", "assertions": [{"type": "custom", "name": "mine"}]})
    assert not [p for p in validate_dataset(ds) if p.severity == "error"]


def test_filter_by_tag_and_id() -> None:
    ds = dataset({"id": "a", "input": "x", "tags": ["t1"]}, {"id": "b", "input": "x", "tags": ["t2"]})
    assert [c.id for c in ds.filter(tags=["t2"]).cases] == ["b"]
    assert [c.id for c in ds.filter(ids=["a"]).cases] == ["a"]
    assert ds.case("b").id == "b"
    with pytest.raises(KeyError):
        ds.case("zz")


def test_empty_dataset_is_an_error() -> None:
    problems = validate_dataset(MigrationDataset(name="e", cases=[]))
    assert problems and problems[0].severity == "error"
