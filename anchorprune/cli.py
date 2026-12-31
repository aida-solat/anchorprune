"""AnchorPrune command-line interface.

Commands:
    anchorprune init --domain procurement
    anchorprune run --input examples/supplier/scenario.json
    anchorprune inspect --run-id run_123
    anchorprune benchmark --input examples/supplier/scenario.json
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from anchorprune.benchmark.harness import run_benchmark
from anchorprune.benchmark.pack import write_pack
from anchorprune.domains.profiles import BUILTIN_PROFILES, get_domain_profile
from anchorprune.scenario import load_scenario, run_scenario

app = typer.Typer(help="Governed Anchored State Pruning for Long-Running AI Agents.")
packs_app = typer.Typer(help="Inspect and validate domain policy packs (v0.7).")
db_app = typer.Typer(help="Inspect and migrate the SQLite run store (v0.9).")
app.add_typer(packs_app, name="packs")
app.add_typer(db_app, name="db")
console = Console()

RUNS_DIR = Path(".anchorprune/runs")


def _save_run(runtime, results) -> Path:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = RUNS_DIR / f"{runtime.graph.run_id}.json"
    payload = {
        "run_id": runtime.graph.run_id,
        "goal": runtime.graph.goal,
        "domain": runtime.domain_profile.name,
        "state": json.loads(runtime.graph.model_dump_json()),
        "audit": runtime.audit.to_list(),
        "metrics": runtime.benchmark_metrics(),
        "steps": [json.loads(r.model_dump_json()) for r in results],
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _print_state_table(summary: dict) -> None:
    table = Table(title="State Graph")
    table.add_column("metric")
    table.add_column("value", justify="right")
    for key, value in summary.items():
        table.add_row(key, str(value))
    console.print(table)


def _print_pruning_table(summary: dict) -> None:
    table = Table(title="Pruning (last step)")
    table.add_column("op")
    table.add_column("count", justify="right")
    for key, value in summary.items():
        table.add_row(key, str(value))
    console.print(table)


@app.command()
def init(domain: str = typer.Option("default", help="Domain profile name.")) -> None:
    """Show the resolved domain profile (weights, budget, thresholds)."""

    if domain not in BUILTIN_PROFILES:
        console.print(
            f"[yellow]Unknown domain '{domain}', using 'default'. "
            f"Available: {', '.join(BUILTIN_PROFILES)}[/yellow]"
        )
    profile = get_domain_profile(domain)
    console.print_json(profile.model_dump_json(indent=2))


@app.command()
def run(
    input: Path = typer.Option(..., exists=True, help="Scenario JSON file."),
    goal: Optional[str] = typer.Option(None, help="Override the scenario goal."),
    config: Optional[Path] = typer.Option(
        None,
        exists=True,
        help="Pipeline config (YAML/JSON) selecting heuristic vs model-based "
        "adapters. Omit for the deterministic mock pipeline.",
    ),
    policy_pack: Optional[str] = typer.Option(
        None,
        "--policy-pack",
        help="Built-in policy pack name to configure governance (e.g. "
        "'contract_review'). Overrides the scenario's domain profile.",
    ),
) -> None:
    """Run a scenario through the AnchorPrune governed runtime."""

    scenario = load_scenario(input)
    if goal:
        scenario["goal"] = goal
    if policy_pack:
        scenario["policy_pack"] = policy_pack

    llm = None
    extractor = None
    compressor = None
    if config is not None:
        from anchorprune.config import build_pipeline, load_config

        pipeline = build_pipeline(load_config(config))
        llm, extractor, compressor = (
            pipeline.llm,
            pipeline.extractor,
            pipeline.compressor,
        )
        console.print(
            f"[dim]Pipeline: llm={pipeline.config.llm.provider.value}, "
            f"extractor={pipeline.config.extractor.mode.value}, "
            f"compressor={pipeline.config.compressor.mode.value}, "
            f"deterministic={pipeline.config.runtime.deterministic_benchmark_mode}[/dim]"
        )

    runtime, results = run_scenario(
        scenario, llm, anchor_extractor=extractor, compressor=compressor
    )
    path = _save_run(runtime, results)

    last = results[-1]
    console.rule(f"[bold green]Run {runtime.graph.run_id}[/bold green]")
    console.print(f"[bold]Goal:[/bold] {runtime.graph.goal}")
    console.print(f"[bold]Domain:[/bold] {runtime.domain_profile.name}\n")

    console.print("[bold]Final model output[/bold]")
    console.print(last.model_output)

    _print_state_table(last.state_summary)
    _print_pruning_table(last.pruning_summary)
    console.print(f"\n[dim]Saved to {path}[/dim]")


@app.command()
def inspect(run_id: str = typer.Option(..., help="Run id to inspect.")) -> None:
    """Inspect a previously saved run: anchors, milestones, audit trail."""

    path = RUNS_DIR / f"{run_id}.json"
    if not path.exists():
        console.print(f"[red]No saved run at {path}[/red]")
        raise typer.Exit(code=1)

    data = json.loads(path.read_text(encoding="utf-8"))
    state = data["state"]

    console.rule(f"[bold]Run {run_id}[/bold]")
    console.print(f"[bold]Goal:[/bold] {data['goal']}  [dim]({data['domain']})[/dim]\n")

    anchors = Table(title="Anchors")
    anchors.add_column("class")
    anchors.add_column("priority")
    anchors.add_column("weight", justify="right")
    anchors.add_column("content")
    for anchor in state["anchors"].values():
        anchors.add_row(
            anchor["anchor_class"],
            anchor["priority"],
            f"{anchor['weight']:.2f}",
            anchor["content"][:70],
        )
    console.print(anchors)

    if state["milestones"]:
        ms = Table(title="Milestones")
        ms.add_column("stage")
        ms.add_column("conf", justify="right")
        ms.add_column("finding")
        for m in state["milestones"].values():
            ms.add_row(m["stage"], f"{m['confidence']:.2f}", m["finding"][:70])
        console.print(ms)

    _print_state_table(data["metrics"]["state_summary"])
    console.print(f"\n[dim]{len(data['audit'])} audit events recorded.[/dim]")


@app.command()
def benchmark(
    input: Path = typer.Option(..., exists=True, help="Scenario JSON file."),
    window: int = typer.Option(3, help="Sliding-window size for Baseline B."),
) -> None:
    """Benchmark AnchorPrune against full-history / window / summary baselines."""

    scenario = load_scenario(input)
    results = run_benchmark(scenario, window=window)

    table = Table(title="AnchorPrune Benchmark")
    table.add_column("method")
    table.add_column("in tok", justify="right")
    table.add_column("out tok", justify="right")
    table.add_column("final ctx", justify="right")
    table.add_column("adherence", justify="right")
    table.add_column("lost anchors", justify="right")

    for res in results.values():
        table.add_row(
            res.method,
            str(res.total_input_tokens),
            str(res.total_output_tokens),
            str(res.final_context_tokens),
            f"{res.constraint_adherence_rate:.0%}",
            f"{res.lost_anchor_rate:.0%}",
        )
    console.print(table)


@app.command()
def pack(
    out: Path = typer.Option(
        Path("benchmarks"), help="Output directory for the report files."
    ),
    window: int = typer.Option(3, help="Sliding-window size for Baseline B."),
) -> None:
    """Run the full benchmark pack and write benchmark_report.md + results.json."""

    paths = write_pack(out, window=window)
    for path in paths:
        console.print(f"[green]Wrote[/green] {path}")


@app.command("governance-eval")
def governance_eval(
    out: Path = typer.Option(
        Path("governance_eval_results"), help="Output directory (never benchmarks/)."
    ),
    window: int = typer.Option(4, help="Messages kept by the sliding-window baseline."),
    before: Optional[Path] = typer.Option(
        None, help="Results JSON of an earlier version, shown next to the current ones."
    ),
    latency: bool = typer.Option(
        False, "--latency", help="Also time governance on this machine (printed only)."
    ),
) -> None:
    """Measure conflict detection and stress cases offline, from the prompt only."""

    from anchorprune.evals.governance import (
        default_datasets,
        measure_latency,
        write_governance_eval,
    )

    earlier = json.loads(before.read_text(encoding="utf-8")) if before else None
    for path in write_governance_eval(out, default_datasets(), window=window, before=earlier):
        console.print(f"[green]Wrote[/green] {path}")
    if latency:
        for row in measure_latency():
            console.print(
                f"{row['payload_blocks']} new blocks: first step {row['first_step_ms']} ms, "
                f"next step {row['next_step_ms']} ms (median, this machine)"
            )


@app.command("real-eval")
def real_eval(
    provider: str = typer.Option(
        "mock", help="LLM provider: mock|openai|anthropic|local."
    ),
    model: str = typer.Option(
        "mock-deterministic", help="Model name for the provider."
    ),
    scenarios: str = typer.Option(
        "coding_agent,contract_review",
        help="Comma-separated scenario names (built-in) or paths.",
    ),
    trials: int = typer.Option(3, help="Number of trials per method."),
    temperature: float = typer.Option(0.0, help="Sampling temperature."),
    policy_pack: str = typer.Option(
        "auto", "--policy-pack", help="auto|none|<pack-name> for AnchorPrune runs."
    ),
    out: Path = typer.Option(
        Path("real_eval_results"), help="Output directory (never benchmarks/)."
    ),
    window: int = typer.Option(3, help="Sliding-window size for the baseline."),
    seed: int = typer.Option(42, help="Seed recorded in metadata."),
    save_contexts: bool = typer.Option(True, help="Write composed contexts."),
    save_raw_outputs: bool = typer.Option(True, help="Write raw model outputs."),
    log_format: str = typer.Option("human", help="Log format: human|json."),
    log_level: str = typer.Option("info", help="Log level: debug|info|warning|error."),
) -> None:
    """Run the observational real-model evaluation harness (v0.8).

    Real-model evaluation is observational; the deterministic benchmark in
    benchmarks/ remains canonical. The mock provider runs fully offline.
    """

    from anchorprune.evals import RealEvalConfig, run_real_eval
    from anchorprune.evals.runner import ProviderUnavailableError
    from anchorprune.observability import configure_logging

    configure_logging(level=log_level, fmt=log_format)

    config = RealEvalConfig(
        provider=provider,  # type: ignore[arg-type]
        model=model,
        scenarios=[s.strip() for s in scenarios.split(",") if s.strip()],
        trials=trials,
        temperature=temperature,
        policy_pack=policy_pack,
        out_dir=str(out),
        window=window,
        seed=seed,
        save_contexts=save_contexts,
        save_raw_outputs=save_raw_outputs,
    )

    try:
        summary, paths = run_real_eval(config)
    except ProviderUnavailableError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        "[yellow]Observational run[/yellow] "
        f"[dim](not the canonical benchmark)[/dim] — "
        f"{summary.provider}/{summary.model}, {summary.trials} trials"
    )
    table = Table(title="Real-model evaluation (observational)")
    table.add_column("scenario")
    table.add_column("method")
    table.add_column("ctx valid", justify="right")
    table.add_column("answer valid", justify="right")
    table.add_column("adv contam", justify="right")
    for agg in summary.aggregates:
        answer = (
            "N/A"
            if agg.model_answer_validity_rate is None
            else f"{agg.model_answer_validity_rate:.0%}"
        )
        table.add_row(
            agg.scenario,
            agg.method,
            f"{agg.context_validity_rate:.0%}",
            answer,
            f"{agg.adversarial_contamination_rate:.0%}",
        )
    console.print(table)
    for path in paths:
        console.print(f"[green]Wrote[/green] {path}")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind host."),
    port: int = typer.Option(8000, help="Bind port."),
    db: Path = typer.Option(
        Path(".anchorprune/anchorprune.db"),
        help="SQLite database path for run persistence.",
    ),
    log_format: str = typer.Option("human", help="Log format: human|json."),
    log_level: str = typer.Option("info", help="Log level: debug|info|warning|error."),
) -> None:
    """Start the local FastAPI service (requires `pip install anchorprune[api]`).

    Local-first: do not expose this service directly to the public internet
    (it has no authentication). See docs/security.md.

    Set ANCHORPRUNE_REVIEW_TOKEN to enable the review endpoints.
    """

    import os

    from anchorprune.observability import configure_logging

    configure_logging(level=log_level, fmt=log_format)

    try:
        import uvicorn

        from anchorprune.api.app import create_app
    except ModuleNotFoundError as exc:  # pragma: no cover - exercised manually
        console.print(
            "[red]The API service requires the optional 'api' extra.[/red]\n"
            "Install it with: [bold]pip install -e \".[api]\"[/bold]"
        )
        raise typer.Exit(code=1) from exc

    application = create_app(
        database_path=str(db),
        review_token=os.environ.get("ANCHORPRUNE_REVIEW_TOKEN"),
    )
    console.print(
        f"[green]AnchorPrune API[/green] on http://{host}:{port}  "
        f"[dim](docs at /docs, db={db})[/dim]"
    )
    console.print(
        "[yellow]Local-first:[/yellow] do not expose this service to the public "
        "internet (it has no authentication)."
    )
    uvicorn.run(application, host=host, port=port)


@db_app.command("migrate")
def db_migrate(
    db: Path = typer.Option(
        Path(".anchorprune/anchorprune.db"), help="SQLite database path."
    ),
) -> None:
    """Apply pending SQLite migrations (idempotent)."""

    import sqlite3

    from anchorprune.storage.migrations import migration_status, run_migrations

    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db))
    try:
        applied = run_migrations(conn)
        status = migration_status(conn)
    finally:
        conn.close()
    if applied:
        console.print(f"[green]Applied migrations:[/green] {applied}")
    else:
        console.print("[dim]No pending migrations. Database is up to date.[/dim]")
    console.print(
        f"Schema version: [bold]{status['current_version']}[/bold] / "
        f"{status['latest_version']}"
    )


@db_app.command("info")
def db_info(
    db: Path = typer.Option(
        Path(".anchorprune/anchorprune.db"), help="SQLite database path."
    ),
) -> None:
    """Show schema version, applied/pending migrations, and row counts."""

    import sqlite3

    from anchorprune.storage.migrations import migration_status

    if not db.exists():
        console.print(f"[yellow]Database does not exist yet:[/yellow] {db}")
        console.print("Run [bold]anchorprune db migrate[/bold] to create it.")
        raise typer.Exit(code=0)

    conn = sqlite3.connect(str(db))
    try:
        status = migration_status(conn)
        counts = {}
        for table in ("runs", "state_snapshots", "audit_events", "step_metrics"):
            try:
                counts[table] = conn.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
            except sqlite3.OperationalError:
                counts[table] = "—"
    finally:
        conn.close()

    console.print(f"[bold]Database:[/bold] {db}")
    console.print(
        f"[bold]Schema version:[/bold] {status['current_version']} / "
        f"{status['latest_version']}"
    )
    migrations = Table(title="Migrations")
    migrations.add_column("version", justify="right")
    migrations.add_column("name")
    migrations.add_column("applied_at")
    for m in status["applied"]:
        migrations.add_row(str(m["version"]), m["name"], m["applied_at"])
    for m in status["pending"]:
        migrations.add_row(str(m["version"]), m["name"], "[yellow]pending[/yellow]")
    console.print(migrations)
    counts_table = Table(title="Row counts")
    counts_table.add_column("table")
    counts_table.add_column("rows", justify="right")
    for name, value in counts.items():
        counts_table.add_row(name, str(value))
    console.print(counts_table)


@app.command()
def doctor() -> None:
    """Diagnose the local AnchorPrune install and optional extras."""

    import platform

    from anchorprune import __version__

    console.print("[bold]AnchorPrune doctor[/bold]\n")
    lines = [
        ("Version", __version__),
        ("Python", platform.python_version()),
    ]

    def _import_ok(module: str) -> bool:
        try:
            __import__(module)
            return True
        except Exception:
            return False

    core_ok = _import_ok("anchorprune.core.runtime")
    lines.append(("Core import", "OK" if core_ok else "FAILED"))

    try:
        from anchorprune.policy_packs import list_policy_packs

        packs = list_policy_packs()
        lines.append(("Policy packs", f"OK ({len(packs)})"))
    except Exception as exc:  # pragma: no cover - defensive
        lines.append(("Policy packs", f"FAILED ({exc})"))

    lines.append(("API extra", "installed" if _import_ok("fastapi") else "missing"))
    lines.append(("OpenAI extra", "installed" if _import_ok("openai") else "missing"))
    lines.append(
        ("Anthropic extra", "installed" if _import_ok("anthropic") else "missing")
    )

    repo_root = Path(__file__).resolve().parents[1]
    examples_ok = (repo_root / "examples").exists()
    dashboard_ok = (repo_root / "dashboard").exists()
    lines.append(("Benchmarks/examples", "OK" if examples_ok else "missing"))
    lines.append(("Dashboard", "present" if dashboard_ok else "missing"))

    table = Table(show_header=False)
    table.add_column("check", style="bold")
    table.add_column("status")
    for label, value in lines:
        table.add_row(label, str(value))
    console.print(table)


@packs_app.command("list")
def packs_list() -> None:
    """List the available built-in domain policy packs."""

    from anchorprune.policy_packs import get_policy_pack, list_policy_packs

    names = list_policy_packs()
    table = Table(title="Available policy packs")
    table.add_column("name")
    table.add_column("version", justify="right")
    table.add_column("description")
    for name in names:
        pack = get_policy_pack(name)
        table.add_row(name, pack.version, (pack.description or "").strip()[:70])
    console.print(table)


@packs_app.command("show")
def packs_show(name: str = typer.Argument(..., help="Policy pack name.")) -> None:
    """Show a built-in policy pack's anchors, patterns, and configuration."""

    from anchorprune.policy_packs import get_policy_pack
    from anchorprune.policy_packs.registry import PolicyPackNotFound

    try:
        pack = get_policy_pack(name)
    except PolicyPackNotFound as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print_json(pack.model_dump_json(indent=2))


@packs_app.command("validate")
def packs_validate(
    target: str = typer.Argument(
        ..., help="Policy pack name (built-in) or path to a YAML/JSON pack file."
    ),
) -> None:
    """Validate a built-in pack (by name) or a pack file (by path)."""

    from anchorprune.policy_packs import has_policy_pack, validate_pack
    from anchorprune.policy_packs.loader import PackLoadError, load_pack
    from anchorprune.policy_packs.registry import get_policy_pack

    try:
        if has_policy_pack(target) and not Path(target).exists():
            pack = get_policy_pack(target)
        else:
            pack = load_pack(target)
    except PackLoadError as exc:
        console.print(f"[red]Could not load pack:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    errors = validate_pack(pack)
    if errors:
        console.print(f"[red]Policy pack '{pack.name}' is invalid:[/red]")
        for err in errors:
            console.print(f"  [red]-[/red] {err}")
        raise typer.Exit(code=1)
    console.print(f"[green]Policy pack '{pack.name}' v{pack.version} is valid.[/green]")


if __name__ == "__main__":
    app()
