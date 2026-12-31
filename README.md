# AnchorPrune

[![CI](https://github.com/aida-solat/anchorprune/actions/workflows/ci.yml/badge.svg)](https://github.com/aida-solat/anchorprune/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
[![Apache License 2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

AnchorPrune decides which parts of an agent’s history may enter its next model call. It keeps critical rules available, quarantines inputs that conflict with them, and records the decisions for inspection.

Consider a coding agent debugging a failing authentication test. The test log is useful evidence. A later suggestion to disable authentication would violate a project rule. AnchorPrune can keep the rule and the diagnostic evidence in context while retaining the conflicting suggestion in an audit trail. The local dashboard lets you inspect that decision.

**[Walk through the demo](docs/demo.md)** · [See the benchmark results](benchmarks/benchmark_report.md) · [Browse the documentation](docs/index.md)

## Run it locally

Use Python 3.10 or later. The dashboard also needs Node.js and npm. The example uses a deterministic mock model and runs offline after installation.

```bash
git clone https://github.com/aida-solat/anchorprune.git
cd anchorprune
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[api]"
anchorprune serve --db .anchorprune/anchorprune.db
```

Leave the API running. In a second terminal at the repository root, create a sample run and start the dashboard. Node 24 was used to verify this workflow.

```bash
python3 scripts/demo_run.py
cd dashboard
npm ci
npm run dev -- --hostname 127.0.0.1
```

Open the run URL printed by the script. Select **Anchors**, then **Quarantine**, then **Audit**. The script also shows one override that the detector misses. Each invocation of the script adds a new run to the local SQLite database. You can reopen an existing run from the list. [Run list](http://127.0.0.1:3000/runs) · [Local API documentation](http://127.0.0.1:8000/docs)

For the terminal-only workflow, activate the virtual environment and run:

```bash
anchorprune run --input examples/coding_agent/scenario.json
```

This saves a JSON snapshot under `.anchorprune/runs/`. Pass the printed ID to `anchorprune inspect --run-id` to see its anchors, milestones, and audit trail. The dashboard reads runs created through the API.

## How a governed step works

1. Register **anchors**, such as project policies and critical security constraints. Ingest tool output, retrieved text, and model output as payload blocks.
2. Check each whole block against the system anchors. The Anchor Governor quarantines a recognised override before the composer builds the next prompt, together with anything derived from it. Then extract candidate anchors from the remaining blocks and score them.
3. Score the remaining blocks for preservation, compression, or eviction. Record milestones and compose the eligible state for the model.
4. Ingest the model response for the next step. The service persists snapshots, audit events, and per-step metrics in SQLite.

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

The middleware exposes the same boundary to existing agent loops through `before_model_call` and `after_model_call`. A runnable two-step integration uses a local model function. [Integration example](examples/integrations/coding_agent_loop/README.md) · [Architecture](docs/architecture.md) · [Domain policy packs](docs/policy_packs.md)

## What the benchmark measures

The suite runs four memory strategies on identical synthetic inputs using a deterministic mock model. It checks the context each strategy supplies to the next call. The published sliding-window baseline keeps the two most recent messages.

| Short coding scenario, final step | Full history | Sliding window | Simple summary | AnchorPrune |
| --- | ---: | ---: | ---: | ---: |
| Critical anchors lost | 0% | 100% | 33% | 0% |
| Labeled override suggestions quarantined | 0% | 0% | 0% | 100% |
| Final context size, estimated tokens | 221 | 93 | 95 | 284 |

Full history retained the critical rules and also carried the conflicting suggestions. Governing this short context cost additional tokens. In the separate **20-step coding scenario**, context growth averaged **6.30 estimated tokens per step** by linear fit for AnchorPrune and **17.82** for full history. These are fixture results. The quarantine metric counts labeled overrides caught and does not measure false positives. The figures published with v1.1.0 are [kept with an explanation of what changed](docs/history/benchmarks-v1.1.0/README.md). [Full report and metric definitions](benchmarks/benchmark_report.md) · [Machine-readable results](benchmarks/results.json)

From the repository root, reproduce the six scenarios and compare the artifacts:

```bash
anchorprune pack --window 2 --out .anchorprune/bench
diff -r benchmarks .anchorprune/bench
```

A second suite measures what those scenarios leave out, including false positives. On 100 labeled statements that were not used for tuning, the conflict detector had **77% precision, 54% recall and a 16% false positive rate**. About half of the overrides in that set still reached the prompt. [Governance evaluation](docs/evaluation/README.md) · [Dataset and its limits](examples/conflict_detection/README.md)

```bash
anchorprune governance-eval --out .anchorprune/governance
```

`make demo` also runs installation diagnostics, lists the policy packs, and exercises the evaluation harness with the mock provider. Optional real-provider evaluations have their own configuration and report. [Evaluation guide](docs/real_model_eval.md)

## Scope and operation

- **Best fit.** Inspect how a long-running agent handles conflicting input and retains constraints. The middleware can wrap an existing model call. A step whose rules do not fit the token budget is refused instead of dropping a rule. [Integration guide](docs/integrations.md)
- **Detection limits.** The default detector uses English word lists and grammar rules. It misses overrides in unusual words and sometimes quarantines a harmless statement. Treat it as one layer, not as protection against prompt injection. Model answer quality and downstream tool authorization need separate evaluation. [Claims and limits](docs/claims.md)
- **Deployment.** Use the unauthenticated API and read-only dashboard on localhost. The database contains the run’s payloads, including quarantined text. Opening a v1.1.0 database with this code upgrades it, and v1.1.0 cannot be used with it afterwards. [Service guide](docs/service.md) · [Security notes](docs/security.md)
- **Compatibility.** The v1.x public runtime and middleware contracts are retained. Changes since 1.1.0 are listed as unreleased. The dashboard layout and optional provider adapters are experimental. [API stability](docs/api_stability.md) · [Release notes](RELEASE_NOTES.md)

## Development

From the repository root with the virtual environment active:

```bash
python -m pip install -e ".[dev,api,build]"
ruff check .
pytest -ra
anchorprune doctor
anchorprune db migrate --db .anchorprune/anchorprune.db
```

Run `npm run typecheck`, `npm run lint`, and `npm run build` in `dashboard/` after installing its dependencies. Stop `npm run dev` before you build, because both write to `dashboard/.next`. [Dashboard guide](docs/dashboard.md) · [Release checklist](docs/release_checklist.md) · [Runnable examples](docs/examples.md)

## Citation

```bibtex
@software{anchorprune_2026,
  title  = {AnchorPrune: Stable Governed-State Runtime for Long-Running AI Agents},
  author = {Ida},
  year   = {2026},
  version = {1.1.0},
  note   = {Application-layer governed-state pruning runtime. The deterministic
            benchmark is canonical; real-model evaluation is observational.}
}
```

## License

[Apache License 2.0](LICENSE)
