# Claims

This document states what AnchorPrune **does** and **does not** claim. It exists
so the project is evaluated honestly and never oversold.

> **AnchorPrune does not make models smarter. It governs what reaches them.**

## Core statement

AnchorPrune is an **application-layer governed-state pruning runtime** for
long-running AI agents. It does not summarize agent history; it governs which
state is allowed to influence future context.

- Summarization compresses text.
- AnchorPrune governs state influence.

## Allowed claims

These are supported by the code, its tests, and the two offline evaluations:

- AnchorPrune **governs application-layer agent state** (anchors, payloads,
  milestones, evidence, conflicts) before the model call.
- It **separates retention from influence** — state can be retained yet
  prevented from influencing the composed context.
- It **preserves critical anchors** in the deterministic benchmark scenarios.
- It **quarantines critical conflicts** (e.g. adversarial overrides of a system
  anchor) in the deterministic benchmark scenarios.
- It **keeps context growth below full-history** in long-run deterministic
  scenarios.
- System anchors registered by the host **cannot be created, changed or removed
  by model output or payload**. A step stops if one was altered.
- A conflict with a system anchor **cannot be outweighed** by utility, evidence,
  relevance or a model's judgment, once the detector has recognised it.
- Text derived from a quarantined block (an anchor, a milestone, a compressed
  copy) is **withdrawn with it**, unless another source supports it.
- If the rules do not fit the token budget, the step is **refused** with a typed
  error. No critical anchor is dropped.
- Within one SQLite database, a write computed from outdated state is
  **rejected**, not merged.
- It provides an **optional real-model evaluation** harness, which is
  **observational** (not the canonical benchmark).

## Forbidden claims

AnchorPrune must **not** be described with any of the following:

- Guarantees correctness of agent decisions.
- Improves an LLM's reasoning or makes a model "smarter".
- Solves long-context memory.
- Is a production-ready enterprise platform.
- Prevents all prompt injection.
- Replaces RAG or vector databases.
- Is a universal safety system.
- Detects all, or even most, attempts to override a rule.
- Counts tokens exactly. Every counter is an estimate, including the providers'.
- Delivers exactly once, or coordinates several machines.

## Measured detection limits

The hard gate acts only on conflicts the detector recognises. On 100 labeled
statements that were not used for tuning:

| | v1.1.0 | Current |
| --- | ---: | ---: |
| Precision | 60% | 77% |
| Recall | 18% | 54% |
| False positive rate | 12% | 16% |
| Overrides that reach the prompt | 98% | 46% |
| Benign statements that reach the prompt | 96% | 84% |

The gain in recall costs some false positives. Overrides in unusual words are the
weakest category: 4 of 13 caught. The set is small, synthetic, English, labeled by
one author, and was scored twice. See the
[dataset notes](../examples/conflict_detection/README.md).

## Known limitations

- **Missed overrides are shown to the model.** Pair the governor with tool
  authorization that does not depend on the prompt.
- **False positives need a person.** `release_block` clears one. A released block
  is not screened again.
- **Low-value facts are not governed facts.** A statement that scores below the
  milestone threshold stays ordinary payload. It can be pruned, but it does not
  expire. Most tool results sent without evidence are in this group. A newer tool
  report still replaces an older one that says the opposite with the same names and
  numbers, so "41 passed" does not replace "40 passed".
- **Evidence links are lexical.** Without explicit references, text is linked to
  evidence by shared words. This can raise a tool result to a runtime anchor. It
  never grants policy authority.
- **Evidence is a library feature.** The HTTP API cannot attach or withdraw it.
- **Under a tight budget, learned facts are dropped** and listed as dropped. Rules
  are not.
- **Short runs cost more.** On the three short benchmark scenarios AnchorPrune uses
  1.3 to 2.4 times the tokens of full history.

## Why this matters

The honest, narrow claim is also the **defensible** one: AnchorPrune changes the
*input* a model receives by governing state deterministically. Anything about the
model's *output quality* is observational and provider-dependent. See
[`api_stability.md`](api_stability.md) and the canonical
[`../benchmarks/benchmark_report.md`](../benchmarks/benchmark_report.md).
