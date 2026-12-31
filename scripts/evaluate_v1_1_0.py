#!/usr/bin/env python3
"""Run the current governance evaluation against the v1.1.0 runtime.

Extracts the package as it was at a git commit into a temporary directory and
runs today's scenarios and labeled statements on it, so the "before" numbers can
be reproduced. The old runtime is not patched. It lacks three things the
evaluation uses, which are handled as an application on v1.1.0 would have had to:

- no evidence invalidation: withdrawing evidence has no effect
- no clock or expiry: time passing has no effect
- no ``restore``: state is reloaded the way the v1.1.0 service did it

Usage: python scripts/evaluate_v1_1_0.py [--commit d1c7ae3] [--out FILE]
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE_COMMIT = "d1c7ae3"  # the last commit of the v1.1.0 code line


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", default=BASELINE_COMMIT)
    parser.add_argument(
        "--out", type=Path, default=ROOT / "docs/evaluation/v1.1.0_results.json"
    )
    parser.add_argument("--window", type=int, default=4)
    args = parser.parse_args()

    archive = subprocess.run(
        ["git", "archive", args.commit, "anchorprune", "examples", "pyproject.toml"],
        cwd=ROOT, check=True, capture_output=True,
    ).stdout
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            if sys.version_info >= (3, 12):
                tar.extractall(tmp, filter="data")
            else:
                tar.extractall(tmp)
        sys.path.insert(0, tmp)

        import anchorprune
        import anchorprune.errors as errors

        assert Path(anchorprune.__file__).is_relative_to(Path(tmp).resolve()) or Path(
            anchorprune.__file__
        ).is_relative_to(tmp), "the old package was not the one imported"

        # Names the evaluation imports that v1.1.0 did not have. It never raised them.
        errors.ConcurrencyConflictError = type("ConcurrencyConflictError", (Exception,), {})
        errors.ContextBudgetExceededError = type("ContextBudgetExceededError", (Exception,), {})
        # Prompts of both versions are measured with the same estimator.
        load("anchorprune.core.tokens", ROOT / "anchorprune/core/tokens.py")
        governance = load("anchorprune.evals.governance", ROOT / "anchorprune/evals/governance.py")

        from anchorprune.anchors.registry import HybridAnchorRegistry
        from anchorprune.core.runtime import AnchorPruneRuntime

        class OldRuntime(AnchorPruneRuntime):
            def __init__(self, llm, domain_profile=None, *, clock=None):
                super().__init__(llm, domain_profile=domain_profile)

            def invalidate_evidence(self, evidence_id, reason=""):
                return None

            def restore(self, graph, metrics):
                self.graph = graph
                self.metrics = dict(metrics)
                self.registry = HybridAnchorRegistry.from_anchors(list(graph.anchors.values()))

        governance.AnchorPruneRuntime = OldRuntime
        sets = {n: ROOT / f"examples/conflict_detection/{n}.json" for n in ("dev", "holdout")}
        results = {
            "commit": args.commit,
            "window": args.window,
            "conflict_detection": {
                name: governance.score_conflicts(governance.load_conflict_set(path))
                for name, path in sets.items()
            },
            "stress": governance.run_stress(window=args.window),
        }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
