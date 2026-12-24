# Token usage and cost accounting

## Usage normalization

| Normalized field | OpenAI Responses `usage` | Anthropic Messages `usage` |
|---|---|---|
| `input_tokens` (all input) | `input_tokens` | `input_tokens + cache_creation_input_tokens + cache_read_input_tokens` |
| `uncached_input_tokens` | `input_tokens - cached_tokens - cache_write_tokens` | `input_tokens` |
| `cache_read_tokens` | `input_tokens_details.cached_tokens` | `cache_read_input_tokens` |
| `cache_write_tokens` | `input_tokens_details.cache_write_tokens` | `cache_creation_input_tokens` |
| `output_tokens` (all output) | `output_tokens` | `output_tokens` |
| `reasoning_tokens` (part of output) | `output_tokens_details.reasoning_tokens` | `output_tokens_details.thinking_tokens` |
| `total_tokens` | `total_tokens` | input + output |

OpenAI reports cache reads and writes as *parts of* `input_tokens`; Anthropic reports them *in
addition to* `input_tokens`. Adding them up the same way for both would double-count one side.
Missing fields stay `None` and are listed in the summary's `missing` counts; negative or
inconsistent values are rejected. Different providers tokenize differently, so token counts are
not directly comparable across providers; costs are.

For multi-round tool cases usage is summed over the rounds of one case.

## Pricing snapshots

```yaml
id: acme-rates
version: "3"
currency: USD
effective_date: 2026-12-01
source: "copied from the providers' pricing pages on 2026-12-01"
verified: true
models:
  "openai:your-openai-model":
    input_per_million: "..."
    cached_input_per_million: "..."
    output_per_million: "..."
  "anthropic:your-claude-model":
    input_per_million: "..."
    cached_input_per_million: "..."
    cache_write_per_million: "..."
    output_per_million: "..."
```

`wisen-migrate pricing-template migration.yaml` prints this with every rate empty. Keys are
`provider:model` (or just the model). Rates are decimals per million tokens.

## Estimates

```text
cost = uncached_input x input rate + cache_read x cached rate + cache_write x cache-write rate + output x output rate
```

Computed with `Decimal` and rounded to six decimals at the end. A component with tokens but no
rate makes the estimate *incomplete* and is listed under `unknown_components`; it is never priced
as zero, and a cost policy criterion treats an incomplete estimate as missing evidence. The
comparison reports both estimates, the difference, the percentage, cost per passed result and the
snapshot label.

Not modelled: service tiers, batch discounts, long-context surcharges, data-residency multipliers,
fast or priority modes, tool and search fees, credits and taxes. Evaluation traffic is not
production traffic. Treat the figures as estimates for comparison, not invoices.

## Live spending limits

See [security.md](security.md#spending-controls) for how the budget is enforced before each request.
