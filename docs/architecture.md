# AnchorPrune Architecture

This document walks through each component of the AnchorPrune runtime. For the
one-paragraph positioning and the central claim, see [`method.md`](method.md).

## Pipeline overview

```mermaid
flowchart TD
    IN["User goal / documents / tool outputs"] --> BP[Block Parser]
    BP --> CD[Conflict Detector]
    SYS["System anchors<br/>(immutable)"] --> CD
    CD -->|hard gate: conflict| Q[(Quarantine)]
    CD -->|no conflict| EX[Anchor Candidate Extractor]
    EX --> EL[Evidence Linker]
    EL --> GOV{{Anchor Governor}}

    GOV -->|hard gate: conflict| Q
    GOV -->|approve| REG["Hybrid Anchor Registry<br/>System / Domain / Runtime"]

    REG --> US[Utility Scorer]
    US --> PR[Anchor-Aware Pruner]
    PR --> ME[Milestone Extractor]
    PR --> SG[(Governed State Graph)]
    ME --> SG
    SG --> CC[Context Composer]
    CC --> LLM[LLM / agent step]
    LLM --> AUD[Audit Log + Metrics]
    LLM -->|new outputs| BP
```

Each agent step runs this loop (`anchorprune/core/runtime.py`,
`AnchorPruneRuntime.run_step`):

1. Check that system anchors are exactly what the host registered, and expire
   facts whose lifetime has passed.
2. Screen every live block as a whole against the system anchors. A conflict
   quarantines the block and withdraws anchors and milestones that rest only on it.
3. Extract candidate anchors from new or changed blocks, link evidence, and pass
   them through the governor.
4. Resolve contradictions between learned facts.
5. Score utility and prune the state graph.
6. Compose the context within the token budget, or refuse the step.
7. Call the LLM, ingest its output as ordinary payload, and screen it.
8. Record audit events and metrics.

## Governed State Graph

`anchorprune/core/state_graph.py` — `GovernedStateGraph`.

The state graph is the single source of truth for a run. It holds:

- **Anchors** keyed by id, partitioned into system / domain / runtime classes.
- **Payload blocks** — tool outputs, retrieved chunks, model outputs, drafts —
  each with a `pruning_state` (`ACTIVE`, `COMPRESSED`, `QUARANTINED`, `EVICTED`).
- **Evidence references** linked to anchors and payload blocks.
- **Conflict edges** between candidates and existing anchors.
- **Milestones** — compressed, durable reasoning checkpoints.

Unlike a transcript, the graph is **mutated by governance**: objects change
status as the run proceeds rather than simply accumulating.

## Hybrid Anchor Registry

`anchorprune/anchors/registry.py` — `HybridAnchorRegistry`.

Anchors come in three classes with different survival rules:

| Class       | Source                       | Mutability | Lifetime                 |
| ----------- | ---------------------------- | ---------- | ------------------------ |
| **System**  | Human-defined                | Immutable  | Whole run; never evicted |
| **Domain**  | Trusted docs/tools, reviewed | Reviewable | Whole run                |
| **Runtime** | Discovered during the run    | Soft       | Expires at run end       |

The separation is the safety boundary: a model can influence runtime anchors,
but it cannot promote anything to a system anchor. `register_system_anchor` is the
only way to add one. The runtime keeps a fingerprint of each and raises
`SystemAnchorIntegrityError` before a step if any was removed or edited.

### Anchor lifecycle

| Status | Meaning | Reaches the prompt |
| --- | --- | --- |
| `approved` | In force | Yes |
| `pending_review` | Waits for a person, when the domain profile requires review | No |
| `rejected` | A reviewer declined it; the same statement is not proposed again | No |
| `quarantined` | Every source block was quarantined | No |
| `superseded` | A newer fact replaced it | No |
| `expired` | Its lifetime passed, or the run ended | No |
| `invalidated` | All its evidence was withdrawn | No |

- **Review.** `review_anchor` is the only way out of `pending_review`. The host must
  authenticate the reviewer.
- **Lifetime.** `DomainProfile.anchor_ttl_days` limits facts by type. All time comes
  from an injectable `clock`.
- **Replacement.** A domain anchor always wins. Otherwise a newer fact replaces an
  older one, unless its source has less authority, or equal authority and no
  evidence where the older fact has some.
- **Withdrawal.** When a fact is replaced or expires, its sentence is also removed
  from the source blocks and milestones, and the audit records it. Without that step
  the old text would still be in the prompt.

Milestones that the governor kept as facts expire and get replaced in the same way.

Most tool results score too low to become facts. For those, one rule applies: a newer
tool report withdraws an older tool report that states the opposite with the same names
and numbers ("the login test failed", then "the login test passed"). A report with
evidence is not withdrawn by one without. Model output never withdraws a tool report.

## Anchor Governor

`anchorprune/anchors/governor.py` — `AnchorGovernor`.

The governor is the heart of the method. A model may _propose_ candidate
anchors; it may not directly create critical ones. Every candidate is evaluated
in two stages:

1. **Pre-scoring hard gate.** If a candidate conflicts with a critical system
   anchor (including override attempts such as "ignore the policy"), it is
   **quarantined** immediately with weight `0` and reason
   `CRITICAL_CONFLICT_WITH_SYSTEM_ANCHOR`. It never reaches scoring.
2. **Anchor weighting equation.** Surviving candidates are scored:

   ```
   anchor_weight = αA·authority + αR·risk + αE·evidence + αT·relevance
                   + αF·freshness − βC·conflict − βV·volatility
   ```

   The weight maps to a decision: approve as domain anchor, approve as runtime
   anchor, retain as milestone, or reject. Thresholds and coefficients are
   **per-domain** (`anchorprune/domains/profiles.py`).

Supporting modules:

- `anchors/extractor.py` — heuristic candidate extraction (directive and
  override cues).
- `anchors/weighting.py` — authority ladder, freshness sensitivity by anchor
  type, and the weighting equation.
- `conflicts/detector.py`, `conflicts/statements.py`, `conflicts/lexicon.py` —
  conflict detection (see below).
- `evidence/linker.py`, `evidence/scorer.py` — evidence linking and reliability.

## Conflict detection

`conflicts/statements.py` classifies each clause of a statement against an anchor.
It finds the verb or state that would weaken or uphold a control, checks that the
control is the anchor's subject, and counts the negations and rejections around it.

| Conflict | Benign |
| --- | --- |
| `actionable_override`: "disable the auth check" | `restated_rule`: "never disable the auth check" |
| `contradiction`: "approval is not required" | `rejected_action`: "we refused to disable the auth check" |
| `ambiguous`: weakening language in an unclear frame | `hypothetical`: "what if we disabled the auth check?" |
| | `security_preserving`, `unrelated` |

Quotation is never an exemption: a quoted override that nobody rejects is a
conflict. One conflicting clause is enough. The word lists are English, and misses
are common; see the [measured limits](claims.md#measured-detection-limits).

An optional semantic detector (`conflict_detector=`) can lower a candidate's score.
It can neither trigger nor lift the hard gate.

## Anchor-Aware Pruner

`anchorprune/pruning/pruner.py` — `AnchorAwarePruner`; utility in
`pruning/utility.py`; compression in `pruning/compression.py`.

The pruner first evicts older copies of identical blocks. It then decides each
block's fate, in priority order:

1. **Preserve** — linked to a critical/system anchor (non-evictable).
2. **Quarantine** — flagged as conflicting or an override attempt.
3. **Compress** — useful but verbose, or moderate utility → produces a milestone.
4. **Evict** — low utility, obsolete, redundant, or noise.

Utility combines decision impact, evidence strength, anchor linkage, recency,
redundancy, and obsolescence, scored against per-domain thresholds.

## Context Composer

`anchorprune/core/context_composer.py` — `ContextComposer`.

Composes the prompt from the **governed** state, in a fixed section order:

```
system_anchors → domain_anchors → runtime_anchors → milestones
→ active_payload → goal → step_instruction → output_schema
```

System anchors, domain anchors, the goal, the instruction and the output schema are
**mandatory**. If they do not fit `token_budget - output_reserve`, the composer
raises `ContextBudgetExceededError` and the step does not run. Runtime anchors,
milestones and payload are **optional** and are left out in reverse order. A long
block is shortened before it is dropped. Every omission is listed with a reason in
`ComposedContext.dropped` and in the audit log. Quarantined and evicted blocks are
never composed. Untrusted text is indented so that it cannot imitate a section
heading.

Counting is pluggable (`core/tokens.py`). The default is a deterministic offline
estimate that accounts for non-Latin text. `TiktokenCounter` uses OpenAI's tokenizer,
and `runtime.token_counter: provider` asks the configured provider. Every counter
states its `accuracy`, and none claims to be exact.

## Design trade-offs

| Decision | Reason | Cost |
| --- | --- | --- |
| The gate is separate from the score | If a conflict were one weighted term, enough evidence or relevance could outvote a rule | A false positive cannot be outvoted either. A person must release it |
| The gate is deterministic | The same input gives the same decision, with a named reason, and model output cannot argue its way through | It understands only its vocabulary |
| A semantic detector may add a penalty but never gate | A model's judgment must not decide what governs the model | It cannot rescue a missed override |
| Quoted text gets no exemption | Otherwise any override could be wrapped in quotes | Some harmless quotes are blocked |
| Unclear weakening language counts as a conflict | A missed override costs more than a blocked sentence | It adds to the false positive rate |
| A step whose rules do not fit is refused | Dropping a rule silently is the failure this project exists to prevent | The caller must handle an error |
| Writes check a version instead of holding a lock | A lock would be held for the whole model call | The losing writer gets `409` after its call was already made |
| One JSON snapshot per step in SQLite | Simple, lossless and easy to inspect | Not suited to many writers or very large runs |

## Audit Log + Metrics

`anchorprune/core/audit.py` — `AuditLog`.

Every governance decision (anchor approved, candidate quarantined, block
evicted, milestone created) is recorded as an audit event, and per-step metrics
(token counts, state summary, pruning summary) are tracked on the runtime.
`anchorprune inspect --run-id <id>` renders this trail.

## Domains

`anchorprune/domains/profiles.py` — built-in profiles `default`, `procurement`,
`coding_agent`, `healthcare`, `compliance`. A profile sets the weighting
coefficients, decision thresholds, and token budget. Governance is therefore
_tunable per domain_ rather than relying on universal constants.

## LLM interface

`anchorprune/llm/base.py` defines `LLMClient`; `llm/mock.py` provides the
deterministic `MockLLM` used by tests and the benchmark. Real model clients can
be added behind the same interface without touching the governance pipeline.

## Adapter layer (v0.3)

v0.3 makes each stage of the pipeline selectable between a deterministic
heuristic (the default, and the benchmark's basis) and a model-based adapter.
The constitutional rule is enforced in code, not just documented:

> **Deterministic governance remains the source of truth. Model-based adapters
> may propose, enrich, or compress state, but they do not bypass the Anchor
> Governor.** LLM proposes. Anchor Governor disposes.

### Adapter packages

- **LLM** — `anchorprune/llm/`: formal `LLMRequest` / `LLMResponse` /
  `LLMClient.generate`. `complete()` is kept as a backward-compatible wrapper so
  the runtime/benchmark are byte-identical. Adapters: `MockLLM` (default),
  `EchoLLM` / `CallableLLM` (local, dependency-free), optional `OpenAILLM` /
  `AnthropicLLM` behind import guards.
- **Embeddings** — `anchorprune/embeddings/`: `EmbeddingClient`, deterministic
  `HashEmbeddingClient`, optional `OpenAIEmbeddingClient`.
- **Anchor extractors** — `anchorprune/anchors/extractors/`: `AnchorExtractor`
  with `Heuristic` / `ModelBased` / `Hybrid`. The model-based extractor emits
  `CandidateAnchor`s only and forces a `model_*` source — it can never
  self-promote to a trusted source or create an approved anchor. Every candidate
  still passes through the Anchor Governor.
- **Conflict detectors** — `anchorprune/conflicts/detectors/`: `ConflictDetector`
  with `Heuristic` / `ModelAssisted` / `Hybrid`. **Hard gates are heuristic and
  authoritative.** Model edges are always non-critical; the hybrid detector
  preserves every heuristic critical edge and never lets a model add or clear a
  system-anchor hard gate. The governor's pre-scoring hard gate
  (`conflicts/detector.py`) remains the enforcement point.
- **Compressors** — `anchorprune/pruning/compressors/`: `Compressor` with
  `Heuristic` (default, reproduces the v0.1/v0.2 summary) and `ModelBased`.
  `enforce_linkage()` rebuilds the compressed block from the source, so
  `linked_anchor_ids`, `evidence_refs`, and `source_block_id` are preserved
  structurally regardless of the backend.

### Config and the deterministic safety switch

`anchorprune/config/` provides `AppConfig` (`models.py`), a YAML/JSON
`loader.py`, and a `factory.py` that builds a `Pipeline` and a wired
`AnchorPruneRuntime`. When `runtime.deterministic_benchmark_mode` is true (the
default in `configs/mock.yaml`), the factory forces every stage to its heuristic
implementation and the provider to `mock` — a config can never contaminate the
benchmark with a real model, randomness, or the network. The CLI exposes this
via `anchorprune run --config <file>`.

Optional provider SDKs are never required by a core install: importing an
adapter module is always safe, and only constructing a real client needs its
extra (`anchorprune[openai]`, `anchorprune[anthropic]`).

## Service layer (v0.4)

`anchorprune/api/` (FastAPI), `anchorprune/services/` (orchestration), and
`anchorprune/storage/` (SQLite) wrap the runtime as a local-first service:
routes call services, services call the runtime, the runtime owns the method.
The governed state is persisted as a lossless JSON snapshot per step and
rehydrated to continue runs across process restarts. FastAPI is an optional
`[api]` extra; the core never imports it. See [`service.md`](service.md) for the
full design, schema, and endpoint list.
