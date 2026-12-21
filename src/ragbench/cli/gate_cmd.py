"""The `gate` command: pass or fail the committed run, for CI and for a laptop.

Prints Markdown, so the same output reads well in a terminal and on the GitHub
Actions summary page.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ..gate.checks import (
    METRICS,
    Scores,
    comparability_problems,
    integrity_problems,
    load_plan,
    read_scores,
    regressions,
)
from ..gold.freeze import GoldSetError

EXIT_GATE_FAILED = 1
EXIT_DATA = 5


def add_options(parser: argparse.ArgumentParser) -> None:
    """Nothing beyond the common options: tolerances live in gate.yaml, so that
    loosening one is a reviewed change rather than a flag."""


def _table(current: Scores, baseline: Scores) -> str:
    lines = [
        "| Configuration | Evidence coverage | Correct answers | Faithfulness (1-5) |",
        "|---|---:|---:|---:|",
    ]
    for name, scores in sorted(current.items()):
        shown = []
        for metric in METRICS:
            new, old = scores.get(metric), baseline.get(name, {}).get(metric)
            change = "" if new is None or old is None else f" ({new - old:+.2f})"
            shown.append("n/a" if new is None else f"{new:.2f}{change}")
        lines.append(f"| {name} | " + " | ".join(shown) + " |")
    return "\n".join(lines)


def run(args: argparse.Namespace, resolved: dict[str, Any], directory: Path) -> int:
    configs = Path(args.config).parent
    try:
        plan = load_plan(configs)
        problems = integrity_problems(resolved, configs, directory)
    except (GoldSetError, ValueError) as exc:
        print(f"ragbench gate: {exc}")
        return EXIT_DATA

    baseline_directory = Path(args.runs_root) / plan["baseline_run"]
    print(f"## RAG evaluation gate\n\nRun `{directory.name}` against baseline "
          f"`{plan['baseline_run']}`. Brackets show the change.\n")
    if not problems:
        current, baseline = read_scores(directory), read_scores(baseline_directory)
        print(_table(current, baseline) + "\n")
        problems = comparability_problems(resolved, baseline_directory) or regressions(
            current, baseline, plan["max_drop"]
        )

    if problems:
        print(f"**FAILED**: {len(problems)} problem(s)\n")
        print("\n".join(f"- {problem}" for problem in problems))
        return EXIT_GATE_FAILED
    print("**PASSED**: the run is complete, its report matches the raw judgements, and no "
          "configuration fell past its limit.")
    return 0
