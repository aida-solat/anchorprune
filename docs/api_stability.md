# API stability

> APIs documented in this file are considered **stable for the v1.x series**
> except where marked **experimental**.

v1.0 freezes the public shape of AnchorPrune. Stable APIs will not change in a
backward-incompatible way within the v1.x series. Experimental surfaces may
change between minor versions.

> AnchorPrune does not make models smarter. It governs what reaches them.

## Stable: runtime

```python
from anchorprune import AnchorPruneRuntime, MockLLM
```

- `AnchorPruneRuntime(llm, *, domain_profile=..., anchor_extractor=..., compressor=...)`
- `AnchorPruneRuntime.from_policy_pack(policy_pack="contract_review", llm=MockLLM())` builds a runtime governed by a policy pack.
- `AnchorPruneRuntime.create_run(*, goal, system_anchors=...)`
- `AnchorPruneRuntime.add_payload(...)` / `AnchorPruneRuntime.add_tool_output(...)`
- `composition = runtime.govern_and_compose(instruction, output_schema=None)` governs state and composes the context.
- `runtime.ingest_model_output(model_output, composition=composition)` records the model response and updates state.
- `AnchorPruneRuntime.run_step(instruction, output_schema=None)` — convenience: govern + compose + model call + ingest.

Two behaviours differ from v1.1.0 and may need handling:

- `govern_and_compose`, `run_step` and `before_model_call` raise
  `ContextBudgetExceededError` when the rules alone exceed the budget. v1.1.0 sent an
  oversized prompt.
- `add_payload` rejects a `decision_impact` outside 0 to 1.

`StepResult` and the governed-state models (`Anchor`, `PayloadBlock`,
`ReasoningMilestone`, `ConflictEdge`, `GovernedStateGraph`, `DomainProfile`) are
stable data shapes.

## Stable: middleware

```python
from anchorprune import AnchorPruneMiddleware
```

- `AnchorPruneMiddleware(domain="…" | policy_pack="…")`
- `AnchorPruneMiddleware.create_run(*, goal, system_anchors=...)`
- `AnchorPruneMiddleware.before_model_call(run_id, *, new_payloads=..., instruction=...)` — returns a `GovernedContext`.
- `AnchorPruneMiddleware.after_model_call(run_id, model_output)`

## Stable: policy packs

```python
from anchorprune.policy_packs import (
    get_policy_pack, list_policy_packs, validate_policy_pack
)
```

- `list_policy_packs() -> list[str]`
- `get_policy_pack(name) -> DomainPolicyPack`
- `validate_policy_pack(pack | name | path) -> DomainPolicyPack`

## Stable: CLI commands

| Command | Purpose |
|---|---|
| `anchorprune run` | Run a scenario through the governed runtime |
| `anchorprune inspect` | Inspect a saved run's anchors / milestones / audit |
| `anchorprune benchmark` | Benchmark one scenario vs. baselines |
| `anchorprune pack` | Generate the deterministic benchmark pack |
| `anchorprune governance-eval` | Measure detection errors and stress cases (experimental) |
| `anchorprune packs list/show/validate` | Inspect and validate policy packs |
| `anchorprune serve` | Start the local-first API service |
| `anchorprune real-eval` | Observational real-model evaluation |
| `anchorprune db migrate/info` | SQLite migrations and status |
| `anchorprune doctor` | Diagnose the install |

CLI **command names and their primary options** are stable for v1.x. Output
formatting (table layout, colors) is not part of the stability contract.

## Stable: API service shape

- The error response shape `{"error": {"code", "message", "details"}}`.
- List endpoints expose `limit`/`offset`/`total` alongside their existing
  fields (`runs`/`count`, `events`, `steps`/`summary`).
- Concurrent writes return `409`; `state_version`, `expected_version` and
  `Idempotency-Key` are optional additions to existing requests and responses.
- The API has **no authentication** (apart from the review token) and is **local-first**; see
  [`security.md`](security.md).

## Experimental (may change in v1.x)

- **Lifecycle and evidence methods** added after v1.1.0: `review_anchor`,
  `release_block`, `complete_run`, `restore`, `adopt_block`, `add_evidence`,
  `update_evidence`, `invalidate_evidence`.
- **New constructor options**: `conflict_detector`, `token_counter`, `clock`. For a
  policy pack, pass them to `build_runtime_from_pack`.
- **Review endpoints** and `POST /runs/{id}/complete`.
- **The conflict detector's verdicts**, its categories, and the
  `governance-eval` output.
- **Real-model, provider-backed evaluation results** — observational only; the
  numbers depend on provider/model/version/temperature/date.
- **Provider adapters** (`OpenAILLM`, `AnthropicLLM`, local callables) — optional
  and may evolve with upstream SDKs.
- **Dashboard UI layout** — a read-only inspection aid, not a stable contract.
- **A model-based judge**, if added later, would be non-canonical and
  experimental.

## What "stable" does not mean

Stability is about the **public shape**, not new guarantees. See
[`claims.md`](claims.md) for what AnchorPrune does and does not claim, and
[`../benchmarks/benchmark_report.md`](../benchmarks/benchmark_report.md) for the
canonical deterministic benchmark.
