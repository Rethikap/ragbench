"""`ragbench hybrid`: dense vs BM25 vs both, on the frozen corpus and questions.

A follow-up study, not a pipeline stage. Needs the chunk sets and the BGE
indexes, but no GPU and no generator.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ..config import DEFAULT_DATA_ROOT, ConfigError
from ..gold.freeze import GoldSetError
from ..report.hybrid import build_report, render
from ..retrieval.hybrid import MODES, load_study, run_study, study_dir

EXIT_DATA = 5


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--data-root",
        type=Path,
        default=DEFAULT_DATA_ROOT,
        metavar="DIR",
        help="root holding the chunk sets and indexes (default: %(default)s)",
    )
    parser.add_argument(
        "--mode",
        action="append",
        choices=MODES,
        help="search mode to run, repeatable. Defaults to all three. "
        "'bm25' needs no index and no model",
    )
    parser.add_argument(
        "--rerank",
        action="append",
        choices=("off", "on"),
        help="rerank level to run, repeatable. Defaults to both",
    )


def run(args: argparse.Namespace, resolved: dict[str, Any], directory: Path) -> int:
    configs_dir = Path(args.config).parent
    try:
        study = load_study(configs_dir)
        target = study_dir(resolved, study, args.runs_root)
        run_study(
            resolved,
            study,
            configs_dir,
            args.data_root,
            target,
            modes=args.mode,
            rerank_levels=args.rerank,
            on_progress=lambda message: print(f"  {message:<60}", end="\r", flush=True),
        )
        report = build_report(
            resolved, study, configs_dir, args.data_root, target, args.runs_root
        )
    except (ConfigError, ValueError, KeyError, OSError, GoldSetError) as exc:
        print(f"ragbench: {exc}")
        return EXIT_DATA
    path = target / "hybrid_report.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8", newline="")
    print()
    print(render(report))
    print(f"\nSaved to {path}")
    return 0
