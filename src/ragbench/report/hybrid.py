"""Scoring the hybrid follow-up with the thesis metrics and the thesis tests."""

from __future__ import annotations

from pathlib import Path
from statistics import median
from typing import Any

from ..cache_keys import chunk_set_key, run_key
from ..chunking.pipeline import arm_params as chunking_params
from ..chunking.pipeline import load_chunks
from ..config import chunk_set_dir
from ..gold.freeze import GOLD_SET_FILENAME, verify_frozen
from ..retrieval.hybrid import cell_name, cell_path
from ..retrieval.pipeline import load_results, results_path
from ..stats.tests import bootstrap_ci, holm, wilcoxon_signed_rank
from .retrieval import score_query

METRICS = ("span_coverage", "ndcg_at_10")
#: Fixed before any result was seen. Holm corrects across all of them.
COMPARISONS = (("hybrid", "dense"), ("bm25", "dense"), ("hybrid", "bm25"))


def build_report(
    resolved: dict[str, Any],
    study: dict[str, Any],
    configs_dir: Path,
    data_root: Path,
    directory: Path,
    runs_root: Path,
) -> dict[str, Any]:
    queries = verify_frozen(
        Path(configs_dir) / GOLD_SET_FILENAME, str(resolved["gold"].get("gold_set_sha", ""))
    )
    digest = str(resolved["corpus"].get("manifest_sha", ""))
    thesis_run = Path(runs_root) / run_key(resolved)
    cells: list[dict[str, Any]] = []
    for chunking in resolved["factors"]["chunking"]:
        params = chunking_params(resolved, chunking)
        chunks = load_chunks(chunk_set_dir(chunk_set_key(digest, params), data_root))
        by_id = {chunk.chunk_id: chunk for chunk in chunks}
        for mode in study["modes"]:
            for rerank in resolved["factors"]["rerank"]:
                path = cell_path(directory, mode, chunking, rerank)
                results = {r.query_id: r for r in load_results(path)}
                if any(query.query_id not in results for query in queries):
                    continue  # not run yet, or interrupted: never score a partial cell
                rows = [score_query(q, results[q.query_id], by_id, chunks) for q in queries]
                latency = sorted(
                    r.dense_latency_ms + r.rerank_latency_ms for r in results.values()
                )
                cell = {
                    "config": cell_name(mode, chunking, rerank),
                    "mode": mode,
                    "chunking": chunking,
                    "rerank": rerank,
                    "n_queries": len(rows),
                    "median_latency_ms": round(median(latency), 2),
                    "per_query": rows,
                }
                for metric in METRICS:
                    cell[metric] = round(sum(row[metric] for row in rows) / len(rows), 4)
                if mode == "dense":
                    cell["same_context_as_thesis"] = _agreement(
                        results, results_path(thesis_run, chunking, study["embedding"], rerank)
                    )
                cells.append(cell)

    if not cells:
        raise ValueError(f"no finished cells under {directory}; run `ragbench hybrid` first")
    return {
        "study": study,
        "thesis_run": run_key(resolved),
        "n_queries": len(queries),
        "cells": cells,
        "comparisons": _compare_all(cells),
    }


def _agreement(results: dict[str, Any], thesis_path: Path) -> str | None:
    """How often the re-run dense arm picks the chunks the thesis run picked.

    The check that this harness is measuring the same system. A cell or two may
    differ, because the thesis ran on a GPU and near-ties can swap on a CPU.
    """
    published = {r.query_id: r for r in load_results(thesis_path)}
    if not published:
        return None
    same = sum(
        [s.chunk_id for s in results[q].selected] == [s.chunk_id for s in r.selected]
        for q, r in published.items()
        if q in results
    )
    return f"{same}/{len(published)}"


def _compare_all(cells: list[dict[str, Any]]) -> dict[str, Any]:
    out = {f"{new} minus {old}": _compare(cells, new, old) for new, old in COMPARISONS}
    out = {name: result for name, result in out.items() if result}
    p_values = {
        f"{name}/{metric}": result[metric]["p_value"]
        for name, result in out.items()
        for metric in METRICS
    }
    # The full family, even when only some modes have been run.
    corrected = holm(p_values, family_size=len(COMPARISONS) * len(METRICS))
    for name, result in out.items():
        for metric in METRICS:
            result[metric]["p_holm"] = corrected[f"{name}/{metric}"]["p_holm"]
    return out


def _compare(cells: list[dict[str, Any]], new: str, old: str) -> dict[str, Any] | None:
    """One paired difference per question, averaged over the other two factors.

    The question is the unit of analysis, as in the thesis: 20 differences, not
    80 rows that repeat the same 20 questions.
    """
    table = {(c["mode"], c["chunking"], c["rerank"]): c for c in cells}
    pairs = [
        (table[(new, *key[1:])], table[key])
        for key in table
        if key[0] == old and (new, *key[1:]) in table
    ]
    if not pairs:
        return None
    out: dict[str, Any] = {"cells_averaged": len(pairs)}
    for metric in METRICS:
        per_pair = [
            [n[metric] - o[metric] for n, o in zip(a["per_query"], b["per_query"], strict=True)]
            for a, b in pairs
        ]
        differences = [sum(values) / len(values) for values in zip(*per_pair, strict=True)]
        mean, low, high = bootstrap_ci(differences)
        out[metric] = {
            "mean_difference": mean,
            "ci_low": low,
            "ci_high": high,
            "p_value": wilcoxon_signed_rank(differences)[0],
            "questions_better": sum(d > 1e-9 for d in differences),
            "questions_worse": sum(d < -1e-9 for d in differences),
        }
    return out


def render(report: dict[str, Any]) -> str:
    lines = [
        f"HYBRID SEARCH FOLLOW-UP  ({report['n_queries']} questions, exploratory)",
        "",
        "| Search | Chunking | Reranking | Evidence coverage | nDCG@10 | Median latency |",
        "|---|---|---|---:|---:|---:|",
    ]
    for cell in report["cells"]:
        lines.append(
            f"| {cell['mode']} | {cell['chunking']} | {cell['rerank']} "
            f"| {cell['span_coverage']:.2f} | {cell['ndcg_at_10']:.2f} "
            f"| {cell['median_latency_ms']:.1f} ms |"
        )
    checks = [c for c in report["cells"] if c.get("same_context_as_thesis")]
    if checks:
        lines += ["", "Dense arm against the thesis run (same chunks, same order):"]
        lines += [f"  {c['config']}: {c['same_context_as_thesis']}" for c in checks]
    for name, comparison in report["comparisons"].items():
        lines += ["", f"{name}, one paired difference per question:"]
        for metric in METRICS:
            row = comparison[metric]
            p = "n/a" if row["p_holm"] is None else f"{row['p_holm']:.3f}"
            lines.append(
                f"  {metric}: {row['mean_difference']:+.3f} "
                f"(95% CI {row['ci_low']:+.3f} to {row['ci_high']:+.3f}), "
                f"better on {row['questions_better']}, worse on {row['questions_worse']}, "
                f"Holm p = {p}"
            )
    return "\n".join(lines)
