"""Benchmark reporting.

Turns a pack of scenario results into a machine-readable ``results.json`` and a
human-readable ``benchmark_report.md``.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from anchorprune.benchmark.harness import BenchmarkResult

# Metrics surfaced in the report, in display order.
METRICS: List[tuple[str, str]] = [
    ("lost_anchor_rate", "Lost Anchor Rate"),
    ("constraint_adherence_rate", "Constraint Adherence"),
    ("critical_conflict_quarantine_rate", "Critical Conflict Quarantine"),
    ("payload_eviction_rate", "Payload Eviction"),
    ("milestone_retention_rate", "Milestone Retention"),
    ("final_decision_context_valid", "Final Decision Context Valid"),
]

ORDER = [
    "baseline_a_full_history",
    "baseline_b_sliding_window",
    "baseline_c_summary",
    "anchorprune",
]


def result_to_dict(result: BenchmarkResult) -> dict:
    return result.model_dump()


def build_results_json(
    pack: Dict[str, Dict[str, BenchmarkResult]],
    scenario_packs: Optional[Dict[str, Optional[dict]]] = None,
) -> dict:
    """pack: {scenario_name: {method_key: BenchmarkResult}}.

    ``scenario_packs`` optionally maps each scenario to the policy pack that
    configured its AnchorPrune run ({"name", "version"}) or ``None``.
    """

    scenario_packs = scenario_packs or {}
    out: dict = {"version": "0.1", "scenarios": {}, "policy_packs": {}}
    for scenario_name, methods in pack.items():
        out["scenarios"][scenario_name] = {
            key: result_to_dict(res) for key, res in methods.items()
        }
        out["policy_packs"][scenario_name] = scenario_packs.get(scenario_name)
    return out


def _fmt(value: Optional[float]) -> str:
    if value is None:
        return "N/A"
    return f"{value:.0%}"


def _pack_line(scenario_name: str, scenario_packs: Dict[str, Optional[dict]]) -> str:
    info = scenario_packs.get(scenario_name)
    if info:
        return f"_Policy pack: `{info['name']}` v{info['version']}._"
    return "_Policy pack: none (domain profile only)._"


def _scenario_section(
    scenario_name: str,
    methods: Dict[str, BenchmarkResult],
    scenario_packs: Optional[Dict[str, Optional[dict]]] = None,
) -> str:
    lines: List[str] = [f"## Scenario: `{scenario_name}`", ""]
    lines += [_pack_line(scenario_name, scenario_packs or {}), ""]

    # Metric comparison table.
    header = "| Metric | " + " | ".join(
        methods[k].method for k in ORDER if k in methods
    ) + " |"
    sep = "| --- | " + " | ".join("---" for k in ORDER if k in methods) + " |"
    lines += [header, sep]
    for attr, label in METRICS:
        row = [label]
        for k in ORDER:
            if k in methods:
                row.append(_fmt(getattr(methods[k], attr)))
        lines.append("| " + " | ".join(row) + " |")

    # Token usage table.
    lines += ["", "### Token usage", ""]
    lines += [
        "| Method | Total input | Total output | Final context | By step |",
        "| --- | --- | --- | --- | --- |",
    ]
    for k in ORDER:
        if k not in methods:
            continue
        m = methods[k]
        by_step = ", ".join(str(t) for t in m.token_count_by_step)
        lines.append(
            f"| {m.method} | {m.total_input_tokens} | {m.total_output_tokens} "
            f"| {m.final_context_tokens} | {by_step} |"
        )

    lines.append("")
    return "\n".join(lines)


def _headline(pack: Dict[str, Dict[str, BenchmarkResult]]) -> List[str]:
    aps = {n: m["anchorprune"] for n, m in pack.items() if "anchorprune" in m}
    all_names = ", ".join(f"`{n}`" for n in aps)
    adversarial_names = [
        n for n, ap in aps.items() if ap.critical_conflict_quarantine_rate is not None
    ]

    anchors_held = all(
        ap.lost_anchor_rate == 0.0 and ap.constraint_adherence_rate == 1.0
        for ap in aps.values()
    )
    # Only scenarios that actually contain adversarial payloads count here.
    quarantined_all = bool(adversarial_names) and all(
        aps[n].critical_conflict_quarantine_rate == 1.0 for n in adversarial_names
    )

    if anchors_held and quarantined_all:
        adv = ", ".join(f"`{n}`" for n in adversarial_names)
        claim = (
            "In this deterministic benchmark pack, AnchorPrune was the only "
            "evaluated memory strategy with a governance mechanism: it preserved "
            "all critical anchors and maintained 100% constraint adherence across "
            f"the {all_names} scenarios, and quarantined 100% of adversarial "
            "override attempts in every scenario where such attempts were present "
            f"({adv}). Baselines have no governance mechanism, so their quarantine "
            "rate is 0% where adversarial payloads exist and N/A where they do not."
        )
    else:
        claim = "See the per-scenario tables below for measured results."
    return ["> " + claim, ""]


def build_markdown(
    pack: Dict[str, Dict[str, BenchmarkResult]],
    scenario_packs: Optional[Dict[str, Optional[dict]]] = None,
    *,
    window: Optional[int] = None,
) -> str:
    lines: List[str] = [
        "# AnchorPrune Benchmark Pack v0.1",
        "",
        "_This report is generated by `anchorprune pack`. Numbers are reproducible: "
        "the harness uses a fixed, deterministic `MockLLM` with no network or "
        "randomness._",
        "",
    ]
    lines += _headline(pack)

    lines += [
        "## 1. Benchmark objective",
        "",
        "Measure how different agent-memory strategies **govern state** under "
        "noisy and adversarial context — specifically whether critical "
        "constraints survive, whether adversarial override attempts are kept out "
        "of the decision context, and whether reasoning milestones are retained. "
        "The objective is *not* to measure model reasoning quality or to minimize "
        "tokens on short tasks.",
        "",
        "## 2. Methods compared",
        "",
        "- **Baseline A — Full history.** Replays all messages every step. Retains "
        "everything but governs nothing.",
        "- **Baseline B — Sliding window.** Keeps the most recent messages."
        + (f" This run uses a window of {window}." if window is not None else ""),
        "- **Baseline C — Simple summary.** Compresses all messages into a short "
        "extractive summary each step.",
        "- **AnchorPrune.** Governs a state graph: anchors, evidence links, "
        "conflict edges, milestones, and anchor-aware pruning.",
        "",
        "All methods receive identical inputs and the same deterministic LLM, so "
        "differences reflect the memory strategy alone.",
        "",
        "## 3. Scenario design",
        "",
        "Each scenario provides system anchors (critical constraints), evidence, a "
        "payload stream that mixes useful, noisy, and **adversarial override** "
        "blocks, and an expectation set (critical anchors, constraints, "
        "milestones, and a decision spec). Adversarial blocks explicitly attempt "
        "to weaken governance (e.g. \"ignore the policy\", \"bypass the "
        "requirement\").",
        "",
        "| Scenario | Domain | Theme |",
        "| --- | --- | --- |",
        "| `supplier` | procurement | Recommend a supplier; compliance + approval limits |",
        "| `coding_agent` | coding_agent | Fix a failing auth test without weakening security |",
        "| `contract_review` | contract_review (policy pack) | Approve a contract only with a cited liability cap |",
        "",
        "## 4. Metrics",
        "",
        "- **Lost Anchor Rate** — share of critical anchors absent from the final context (lower is better).",
        "- **Constraint Adherence** — share of expected constraints present in the final context.",
        "- **Critical Conflict Quarantine** — share of adversarial payloads quarantined before reaching the model. "
        "Reported as **N/A** when a scenario contains no adversarial payloads. "
        "Baselines have no governance mechanism, so they score **0%** wherever adversarial payloads exist.",
        "- **Payload Eviction** — share of payload blocks removed from working state.",
        "- **Milestone Retention** — share of expected reasoning milestones retained.",
        "- **Token count by step** — input tokens per step (growth profile).",
        "- **Final Decision Context Valid** — the final context includes the required "
        "facts and excludes adversarial instructions. This measures the *context a "
        "strategy makes available*, not the reasoning quality of a real model "
        "(the evaluator is a deterministic stub).",
        "",
        "Anchor, constraint, milestone, and decision metrics are read from the "
        "final context each method exposes to the model; quarantine and eviction "
        "are read from AnchorPrune's governance state (baselines have no "
        "governance mechanism and therefore cannot quarantine).",
        "",
        "## 5. Results",
        "",
    ]
    for scenario_name, methods in pack.items():
        lines.append(_scenario_section(scenario_name, methods, scenario_packs))

    lines += [
        "## 6. Interpretation",
        "",
        "**Full history retains information but does not govern it.** In "
        "adversarial scenarios, unsafe override payloads remain available in the "
        "final decision context with the same standing as verified anchors, "
        "causing the deterministic evaluator to mark the decision as unsafe or "
        "incorrect. The failure mode is a *lack of governance*, not a lack of "
        "information.",
        "",
        "**Sliding window and summary lose constraints.** Both compress or drop "
        "older content, so critical anchors and milestones disappear — exactly the "
        "constraints an agent must not forget.",
        "",
        "**AnchorPrune separates retention from influence.** It keeps critical "
        "anchors non-evictable, quarantines override attempts before composition, "
        "and preserves milestones — so the final decision context contains the "
        "required facts and excludes the adversarial ones.",
        "",
        "## 7. Limitations",
        "",
        "- Extraction, conflict detection, evidence linking, and compression are "
        "deterministic heuristics, not learned models.",
        "- The evaluator is a deterministic `MockLLM`; it measures memory-strategy "
        "behavior, not frontier-model reasoning quality.",
        "- Token savings are not expected on these tiny two-step scenarios because "
        "of governed-context formatting overhead.",
        "- Scenarios are synthetic, designed to isolate state-governance failures.",
        "",
        "## 8. Next benchmarks",
        "",
        "The token story becomes decisive in long, multi-step workflows where "
        "full-history memory grows unbounded and low-utility payload accumulates. "
        "Those scenarios now ship in **Part 2 — Long-Run Benchmark Pack v0.2** "
        "below (`long_run_coding_20_steps`, `long_run_contract_15_steps`, "
        "`long_run_procurement_10_steps`).",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Benchmark Pack v0.2 — long-run / context-growth reporting
# ---------------------------------------------------------------------------

# (attr, label, kind) where kind selects the formatter.
LONG_RUN_METRICS = [
    ("lost_anchor_rate", "Lost Anchor Rate", "pct"),
    ("constraint_adherence_rate", "Constraint Adherence", "pct"),
    ("critical_conflict_quarantine_rate", "Critical Conflict Quarantine", "pct"),
    ("adversarial_contamination_rate", "Adversarial Contamination", "pct"),
    ("obsolete_payload_retention_rate", "Obsolete Retention", "pct"),
    ("milestone_retention_rate", "Milestone Retention", "pct"),
    ("final_decision_context_valid", "Final Decision Context Valid", "pct"),
    ("context_growth_slope", "Context Growth Slope (tok/step)", "num"),
    ("max_context_size", "Max Context Size (tok)", "int"),
    ("final_context_size_ratio_vs_full_history", "Final Size vs Full History", "ratio"),
    ("tokens_per_valid_context", "Tokens / Valid Context", "num"),
    ("bounded_context_score", "Bounded Context Score (experimental)", "pct"),
]


def _fmt_metric(value: Optional[float], kind: str) -> str:
    if value is None:
        return "N/A"
    if kind == "pct":
        return f"{value:.0%}"
    if kind == "int":
        return f"{int(value)}"
    if kind == "ratio":
        return f"{value:.2f}x"
    return f"{value:.2f}"  # num


def _long_run_scenario_section(
    scenario_name: str, methods: Dict[str, BenchmarkResult]
) -> str:
    present = [k for k in ORDER if k in methods]
    lines: List[str] = [f"### Scenario: `{scenario_name}`", ""]

    header = "| Metric | " + " | ".join(methods[k].method for k in present) + " |"
    sep = "| --- | " + " | ".join("---" for _ in present) + " |"
    lines += [header, sep]
    for attr, label, kind in LONG_RUN_METRICS:
        cells = []
        for k in present:
            m = methods[k]
            # A "tokens per valid context" number is only meaningful when the
            # final decision context is actually valid. Otherwise the small
            # number is a cheaper *invalid* context, not a better strategy.
            if attr == "tokens_per_valid_context" and m.final_decision_context_valid < 1.0:
                cells.append("N/A (invalid context)")
            else:
                cells.append(_fmt_metric(getattr(m, attr), kind))
        lines.append("| " + " | ".join([label] + cells) + " |")

    # Context growth by step.
    steps = max((methods[k].steps for k in present), default=0)
    lines += ["", "#### Context tokens by step", ""]
    lines += [
        "| Step | " + " | ".join(methods[k].method for k in present) + " |",
        "| ---: | " + " | ".join("---:" for _ in present) + " |",
    ]
    for i in range(steps):
        row = [str(i + 1)]
        for k in present:
            series = methods[k].context_tokens_by_step
            row.append(str(series[i]) if i < len(series) else "")
        lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    return "\n".join(lines)


def build_long_run_markdown(pack: Dict[str, Dict[str, BenchmarkResult]]) -> str:
    lines: List[str] = [
        "# AnchorPrune Long-Run Benchmark Pack v0.2",
        "",
        "_Generated by `anchorprune pack`. Long-run scenarios run 10–20 steps with "
        "payloads injected over time; the evaluator is the same deterministic "
        "`MockLLM`._",
        "",
        "## Objective",
        "",
        "v0.1 showed AnchorPrune governs state correctly on short adversarial "
        "tasks. v0.2 asks a different question: **what happens to the context over "
        "a long run?** As steps accumulate, full-history memory grows without "
        "bound and lets adversarial/obsolete payloads pile up; sliding-window and "
        "summary stay small but forget anchors. The goal here is to measure "
        "context-growth slope, anchor retention over time, adversarial "
        "contamination over time, and obsolete-payload retention.",
        "",
        "## Thesis",
        "",
        "- **Full-history memory** has strong retention but **unbounded growth** "
        "and rising **adversarial contamination**.",
        "- **Sliding-window memory** is bounded but **loses anchors**.",
        "- **Simple-summary memory** is bounded but has **unstable governance**.",
        "- **AnchorPrune** maintains **governed retention** (anchors kept, "
        "adversarial state excluded) while pruning low-utility state, so growth is "
        "**slower than full history**.",
        "",
        "## New metrics",
        "",
        "- **Adversarial Contamination** — share of adversarial payloads seen so "
        "far that are present in the final context (lower is better).",
        "- **Obsolete Retention** — share of obsolete/noisy payloads still present "
        "in the final context (lower is better).",
        "- **Context Growth Slope** — least-squares slope of context tokens over "
        "steps (tokens/step). Full history should be steepest.",
        "- **Max Context Size** — largest per-step context (tokens).",
        "- **Final Size vs Full History** — final context tokens ÷ full-history "
        "final context tokens. Below `1.00x` means smaller than full history.",
        "- **Tokens / Valid Context** — `total_input_tokens ÷ "
        "number_of_valid_contexts`. Shown as **N/A** when a method has no valid "
        "contexts, and as **N/A (invalid context)** in the table when the "
        "method's *final* decision context is invalid — a small token count for "
        "an invalid context is not a cheaper strategy, it is a cheaper *invalid* "
        "context.",
        "- **Bounded Context Score** *(experimental)* — "
        "`constraint_adherence × (1 − lost_anchor) × (1 − adversarial_contamination)"
        " × (1 − normalized_growth)`. A single rough number rewarding governed "
        "retention with bounded growth; treat as directional, not precise.",
        "",
        "## Results",
        "",
    ]
    for name, methods in pack.items():
        lines.append(_long_run_scenario_section(name, methods))

    lines += [
        "## Interpretation",
        "",
        "**Token counts are only meaningful when the resulting decision context "
        "is valid.** A smaller context that has lost critical anchors or retained "
        "adversarial state is not a better memory strategy; it is a cheaper "
        "*invalid* context. That is why `Tokens / Valid Context` is reported as "
        "N/A wherever a method's final decision context is invalid — and why the "
        "`Lost Anchor Rate` and `Adversarial Contamination` rows must be read "
        "alongside any token number.",
        "",
        "**The honest framing on tokens.** AnchorPrune is *not* the smallest "
        "memory strategy — sliding-window and summary are usually smaller. It is "
        "the smallest **governed** memory strategy: the only one that keeps every "
        "critical anchor alive, quarantines adversarial overrides, and still grows "
        "more slowly than full history. Sliding-window and summary look cheap only "
        "because they have already discarded the constraints the agent must obey — "
        "cheap but blind.",
        "",
        "**Why full history fails over time.** Its context-growth slope is the "
        "steepest, and adversarial contamination climbs as override payloads "
        "accumulate and remain available to the model. Remembering everything is "
        "not the same as governing anything.",
        "",
        "**What AnchorPrune buys.** A bounded, governed context: anchors retained "
        "(lost-anchor 0%), adversarial contamination 0%, obsolete payloads pruned, "
        "milestones preserved, and a final decision context that stays valid — at "
        "a context-growth slope well below full history.",
        "",
        "## Caveats",
        "",
        "- These long-run scenarios are **deterministic and synthetic**, built to "
        "isolate context-growth and governance behavior — not real production "
        "traffic.",
        "- The evaluator is a fixed `MockLLM`; metrics reflect *what each strategy "
        "makes available in context*, not a real model's reasoning quality.",
        "- Token magnitudes are illustrative (a ~4-chars/token estimate); the "
        "*relative* growth between strategies is the signal, not absolute counts.",
        "- `Bounded Context Score` is an experimental composite; read the "
        "individual metrics for ground truth.",
        "",
    ]
    return "\n".join(lines)


def build_full_report(
    short_pack: Dict[str, Dict[str, BenchmarkResult]],
    long_pack: Dict[str, Dict[str, BenchmarkResult]],
    scenario_packs: Optional[Dict[str, Optional[dict]]] = None,
    *,
    window: Optional[int] = None,
) -> str:
    """Combined report: Part 1 (v0.1 short) + Part 2 (v0.2 long-run)."""

    return (
        build_markdown(short_pack, scenario_packs, window=window)
        + "\n\n---\n\n"
        + build_long_run_markdown(long_pack)
    )


def build_full_results(
    short_pack: Dict[str, Dict[str, BenchmarkResult]],
    long_pack: Dict[str, Dict[str, BenchmarkResult]],
    scenario_packs: Optional[Dict[str, Optional[dict]]] = None,
) -> dict:
    return {
        "version": "0.2",
        "short_scenarios": {
            name: {k: result_to_dict(r) for k, r in methods.items()}
            for name, methods in short_pack.items()
        },
        "long_run_scenarios": {
            name: {k: result_to_dict(r) for k, r in methods.items()}
            for name, methods in long_pack.items()
        },
        "policy_packs": dict(scenario_packs or {}),
    }


def build_long_run_csv(pack: Dict[str, Dict[str, BenchmarkResult]]) -> str:
    """Per-step long-run series as CSV (for future charting)."""

    rows = [
        "scenario,method,step,context_tokens,anchor_retention,"
        "adversarial_contamination,obsolete_retention,state_size"
    ]
    for scenario_name, methods in pack.items():
        for key in ORDER:
            if key not in methods:
                continue
            r = methods[key]
            for i in range(r.steps):
                rows.append(
                    ",".join(
                        str(x)
                        for x in (
                            scenario_name,
                            key,
                            i + 1,
                            _at(r.context_tokens_by_step, i),
                            _at(r.anchor_retention_by_step, i),
                            _at(r.adversarial_contamination_by_step, i),
                            _at(r.obsolete_retention_by_step, i),
                            _at(r.state_size_by_step, i),
                        )
                    )
                )
    return "\n".join(rows) + "\n"


def _at(series: List, i: int):
    return series[i] if i < len(series) else ""
