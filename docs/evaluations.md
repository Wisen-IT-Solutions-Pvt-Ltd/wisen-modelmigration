# Evaluations

## Verdicts

`PASS`, `FAIL`, `ERROR` (the evaluator or the provider could not produce a verdict), `SKIPPED`
(nothing to evaluate) and `INCONCLUSIVE` (the evaluator ran but cannot decide, for example a
regex on output longer than its input limit). A side result is `FAIL` if any evaluator failed,
otherwise `ERROR` if any errored, otherwise `INCONCLUSIVE`, otherwise `PASS`. An evaluator error
never counts as a pass.

Every case gets an implicit `response_status` check (the outcome must be `completed` or a tool
handoff), unless it declares an explicit `outcome` assertion, for example to test a refusal.

## Assertions

```json
{"type": "regex", "pattern": "^ORD-[0-9]+$", "full_match": true, "critical": true}
```

Keys other than `type`, `id`, `critical`, `weight` and `description` are the assertion's
parameters.

| Type | Parameters | Passes when |
|---|---|---|
| `exact` | `expected`, `strip` (default true) | text equals `expected` |
| `case_insensitive` | `expected` | equal ignoring case |
| `normalized` | `expected` | equal ignoring case and runs of whitespace |
| `contains` / `not_contains` | `value`, `case_sensitive` | substring present / absent |
| `keywords` | `keywords`, `mode` (`all`/`any`), `case_sensitive` | keywords present |
| `max_length` | `chars` | text is not longer |
| `json_valid` | | output parses as JSON |
| `json_schema` | `schema` | validates (Draft 2020-12, formats checked) |
| `required_fields` | `fields` (dot paths) | all present |
| `field_types` | `types` (`{path: string/number/integer/boolean/array/object/null}`) | types match |
| `field_equals` | `path`, `value` | value equal |
| `regex` | `pattern`, `flags` (`IGNORECASE`, `MULTILINE`, `DOTALL`), `full_match` | pattern matches |
| `numeric_tolerance` | `expected`, `tolerance`, `relative`, `path` | within tolerance (text must contain exactly one number unless `path` is set) |
| `tool_call` | `name`, `arguments`, `required_arguments`, `argument_schema` | a matching call was made |
| `tool_calls_match` | `calls`, `ordered`, `allow_extra` | the calls match the list |
| `tool_count` | `count`, `min`, `max` | the number of calls fits |
| `no_tool_calls` | | no calls |
| `outcome` | `expected` (outcome or list) | the response outcome is one of them |
| `custom` | `name`, any parameters | the registered function returns true |

Case fields map to assertions: `expected_output` -> `exact`/`case_insensitive`/`normalized`,
`expected_keywords` -> `keywords`, `expected_schema` (or the policy schema) -> `json_schema`,
`expected_tool_calls` -> `tool_calls_match`, `expect_no_tool_calls` -> `no_tool_calls`.

## Custom assertions

```python
from wisen_modelmigration import register_assertion

def mentions_order(response, case, order_id):
    return (order_id in (response.text or ""), f"order {order_id} not mentioned")

register_assertion("mentions_order", mentions_order)
# dataset: {"type": "custom", "name": "mentions_order", "order_id": "demo-123"}
```

Only functions registered in your process can run. A dataset that tries to embed code (`code`,
`source` or `expression` keys) is rejected.

## Regular-expression safety

Patterns are limited to 512 characters; backreferences are refused; the parsed pattern is
refused when a repeated element contains another quantifier or an alternation (the shapes behind
catastrophic backtracking, such as `(a+)+` or `(\w+\s?)+`); input is limited to 100,000
characters; and matching runs with a one-second time limit. The screen is conservative: some safe
patterns, such as `(ab|cd)+`, are rejected too.

## Structured output

For each response with a schema the result records, separately: whether provider enforcement was
requested, whether the output parsed, whether it validated, whether the other structured and
custom checks (business rules) passed, and which required fields were missing. Summaries give the
conformance rate (valid / responses with a schema), refusals, truncations and field omission
counts.

## Repetitions and statistics

`repetitions` runs every case several times. Summaries then include per-case pass rates and their
variance. Pass rates come with a 95% Wilson interval. The paired comparison uses an exact McNemar
test on discordant pairs and runs only with at least 10 paired verdicts; below that, or below 20
paired latency samples, the report says the comparison is inconclusive.

## LLM-as-judge (optional)

```python
from wisen_modelmigration import JudgeConfig, ModelTarget, run_judges

judge = JudgeConfig(id="support-quality", target=ModelTarget(provider="openai", model="your-judge-model"),
                    rubric="Does the answer resolve the customer's issue accurately and politely?")
judgements = await run_judges(report, dataset, [judge], allow_content_transmission=True,
                              budget_usd="2.00", pricing=pricing)
```

Judges are off by default, need explicit permission to send content and a budget, use a
versioned prompt and a structured output schema, and produce *subjective* results kept apart from
deterministic verdicts. Reports disclose when a single judge is used or when a judge shares a
provider with the source or target. Calibrate with `calibrate_judge(results, human_labels, judge_id)`
(agreement and Cohen's kappa) before relying on a judge in a policy (`minimum_judge_pass_rate`).
