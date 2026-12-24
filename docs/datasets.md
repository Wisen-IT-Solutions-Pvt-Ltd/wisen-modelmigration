# Datasets and recordings

## Test cases

| Field | Meaning |
|---|---|
| `id` | unique, `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}` |
| `name` | optional label |
| `input` | text, or a list of conversation turns |
| `context` | optional text sent as a separate block before the final user input |
| `expected_output` + `match` | `exact` (default, whitespace-trimmed), `case_insensitive` or `normalized` (whitespace and case) |
| `expected_keywords` | all must appear (case-insensitive) |
| `expected_schema` | JSON Schema the output must satisfy (overrides `request_policy.output_schema` for the case) |
| `expected_tool_calls` | `[{"name", "arguments" (subset match), "required_arguments", "argument_schema", "position"}]` |
| `expect_no_tool_calls` | the response must not call tools |
| `tool_fixtures` | `[{"tool", "arguments" (subset match or null), "result", "is_error"}]` |
| `assertions` | explicit assertions, see [evaluations.md](evaluations.md) |
| `tags`, `priority` (`critical`/`high`/`medium`/`low`), `weight`, `metadata` | reporting and policy |

Conversation turns: `{"role": "user" | "assistant", "content": ...}`,
`{"role": "tool_call", "tool_name", "call_id", "arguments"}` and
`{"role": "tool_result", "call_id", "result", "is_error"}`. All scripted turns are replayed
history; only the final model turn is generated. A conversation starts with a user turn and
ends with a user or tool-result turn.

## File formats

```text
dataset.json    {"name": "...", "version": "1", "cases": [ ... ]}   or a bare list of cases
dataset.yaml    the same, in YAML (safe loader)
dataset.jsonl   one case per line; optional first line {"dataset": {"name": "...", "version": "..."}}
dataset.csv     id,input[,name,context,expected_output,match,expected_keywords,tags,priority,weight]
                (keywords and tags separated by "|")
```

```bash
wisen-migrate validate-dataset dataset.jsonl --config migration.yaml
```

Validation reports errors (blocking) and warnings: duplicate IDs, invalid schemas, unknown or
unsafe assertions, custom assertions that are not registered or that embed code, expected tools or
fixtures for undefined tools, tool results without a matching call, oversized inputs, and cases
without expectations. Critical cases must have at least one explicit expectation.

## Fingerprints

`MigrationDataset.fingerprint()` is a SHA-256 over the canonical JSON of the name, version and
cases. Reports record it; regression comparison refuses runs over different fingerprints unless
you pass a case mapping.

## Recordings

Offline evaluation replays recorded raw provider responses:

```json
{
  "format": "wisen-modelmigration.recordings",
  "version": 1,
  "entries": [
    {"case_id": "case-001", "side": "source", "repetition": 0, "provider": "openai",
     "latency_ms": 812.5, "attempts": 1, "rounds": [{"...": "raw Responses API object"}]},
    {"case_id": "case-001", "side": "target", "repetition": 0, "provider": "anthropic",
     "response": {"...": "raw Messages API object"}},
    {"case_id": "case-002", "side": "target", "repetition": 0, "provider": "anthropic",
     "error": {"kind": "rate_limit", "status_code": 429}}
  ]
}
```

`rounds` holds one raw response per tool round; `response` is shorthand for one round. A
missing entry makes that side `SKIPPED` ("no recorded response") and the run `incomplete`. A live
run with `--record-to` writes this file. Recordings contain prompts and outputs: store them like
any other sensitive data.
