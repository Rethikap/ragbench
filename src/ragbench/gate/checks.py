"""Checks over committed run artefacts. No GPU, no corpus, no API key.

CI cannot regenerate 160 answers with a 7B model, and pretending otherwise would
mean testing a stand-in. It can check three things from files in git:

1. The current config has a scored run. The prompt is part of the run id, so an
   edited prompt points at a run that does not exist until it is re-scored.
2. That run is complete, its stages belong together, and its published judge
   report is what the raw judgements actually say.
3. No configuration fell further below the baseline run than gate.yaml allows.

Span coverage is read from the committed retrieval report, because recomputing
it needs the chunk text, which is not in git. The report is checked against the
raw retrieval records so that a stale one is caught.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from ..config import RESOLVED_FILENAME
from ..generation.pipeline import answers_path, load_answers
from ..gold.freeze import GOLD_SET_FILENAME, verify_frozen
from ..hashing import sha256_text
from ..judging.base import UNPARSED, judge_params
from ..judging.pipeline import judgements_path, load_judgements
from ..report.judge import build_report as judge_report
from ..retrieval.pipeline import cells, config_name, load_results, results_path

GATE_FILENAME = "gate.yaml"
METRICS: tuple[str, ...] = ("span_coverage", "correct_rate", "faithfulness")
#: Absorbs float noise, so a fall of exactly the tolerance passes.
EPSILON = 1e-9

Scores = dict[str, dict[str, float]]


def load_plan(configs_dir: Path) -> dict[str, Any]:
    path = Path(configs_dir) / GATE_FILENAME
    if not path.is_file():
        raise ValueError(f"no gate settings at {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    plan = data.get("gate") if isinstance(data, dict) else None
    if not isinstance(plan, dict) or not plan.get("baseline_run"):
        raise ValueError(f"{path}: expected a 'gate:' mapping with a baseline_run")
    if not isinstance(plan["baseline_run"], str):
        raise ValueError(f"{path}: baseline_run was read as a number; put it in quotes")
    limits = plan.get("max_drop") or {}
    if set(limits) != set(METRICS):
        raise ValueError(f"{path}: max_drop must set exactly {', '.join(METRICS)}")
    return {
        "baseline_run": plan["baseline_run"],
        "max_drop": {name: float(limits[name]) for name in METRICS},
    }


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def integrity_problems(
    resolved: Mapping[str, Any], configs_dir: Path, run_directory: Path
) -> list[str]:
    """Everything that makes this run's numbers untrustworthy. Empty is good."""
    run_directory = Path(run_directory)
    if not any((run_directory / "judge").glob("*-rerank_*.jsonl")):
        return [
            f"no scored results for run {run_directory.name}. The prompt or another setting "
            "changed since the last scored run: run retrieve, generate, judge and their "
            "reports, then commit the results"
        ]

    queries = verify_frozen(
        Path(configs_dir) / GOLD_SET_FILENAME, str(resolved["gold"].get("gold_set_sha", ""))
    )
    wanted = {query.query_id for query in queries}
    passes = max(1, int(judge_params(resolved).get("passes", 1)))
    expected = sorted((query_id, index) for query_id in wanted for index in range(passes))
    retrieval = {
        config["config"]: {row["query_id"]: row for row in config["per_query"]}
        for config in _read_json(run_directory / "retrieval_report.json").get("configs", [])
    }

    problems: list[str] = []
    for cell in cells(resolved):
        name = config_name(*cell)
        results = {r.query_id: r for r in load_results(results_path(run_directory, *cell))}
        answers = {a.query_id: a for a in load_answers(answers_path(run_directory, *cell))}
        judgements = load_judgements(judgements_path(run_directory, *cell))
        reported = retrieval.get(name, {})

        for stage, found in (
            ("retrieval", results), ("answers", answers), ("retrieval report", reported)
        ):
            if set(found) != wanted:
                problems.append(f"{name}: {stage} covers {len(wanted & set(found))} of "
                                f"{len(wanted)} questions")
        if sorted((j.query_id, j.pass_index) for j in judgements) != expected:
            problems.append(f"{name}: expected {len(expected)} judgements, one per question "
                            f"per pass; found {len(judgements)}")
        if unparsed := sum(j.verdict == UNPARSED for j in judgements):
            problems.append(f"{name}: {unparsed} unparsed judgement(s)")

        for query_id in sorted(wanted & set(answers) & set(results)):
            answer, result = answers[query_id], results[query_id]
            if tuple(answer.context_chunk_ids) != tuple(s.chunk_id for s in result.selected):
                problems.append(f"{name} {query_id}: answer was not written from the "
                                "retrieved chunks on disk")
            row = reported.get(query_id)
            if row and (row["tokens_used"], row["n_chunks"]) != (
                result.tokens_used, result.n_chunks
            ):
                problems.append(f"{name} {query_id}: retrieval report is out of date")
        stale = {
            j.query_id for j in judgements
            if j.query_id in answers
            and j.answer_sha256 != sha256_text(answers[j.query_id].answer)
        }
        problems += [f"{name} {q}: judgement scored a different answer" for q in sorted(stale)]

    recomputed = judge_report(dict(resolved), configs_dir, run_directory)
    if recomputed != _read_json(run_directory / "judge_report.json"):
        problems.append("judge_report.json does not match the raw judgements; rebuild it with "
                        "`ragbench report judge`")
    return problems


def read_scores(run_directory: Path) -> Scores:
    """``{configuration: {metric: mean}}`` from one run's two reports."""
    scores: Scores = {}
    for config in _read_json(Path(run_directory) / "retrieval_report.json").get("configs", []):
        values = [float(row["span_coverage"]) for row in config["per_query"]]
        if values:
            scores.setdefault(config["config"], {})["span_coverage"] = sum(values) / len(values)
    for config in _read_json(Path(run_directory) / "judge_report.json").get("configs", []):
        if config.get("n_judgements"):
            entry = scores.setdefault(config["config"], {})
            entry["correct_rate"] = float(config["correct_rate"])
            if config["scores"]["faithfulness"] is not None:
                entry["faithfulness"] = float(config["scores"]["faithfulness"])
    return scores


def comparability_problems(resolved: Mapping[str, Any], baseline_directory: Path) -> list[str]:
    """Scores are comparable only under the same questions, judge and rubric."""
    baseline = _read_json(Path(baseline_directory) / RESOLVED_FILENAME)
    if not baseline:
        return [f"baseline run not found: {baseline_directory}"]
    problems = []
    if baseline["gold"].get("gold_set_sha") != resolved["gold"].get("gold_set_sha"):
        problems.append("the question set differs from the baseline's")
    if judge_params(baseline) != judge_params(resolved):
        problems.append("the judge or its rubric differs from the baseline's")
    if problems:
        problems.append("scores cannot be compared; choose a new baseline_run in gate.yaml")
    return problems


def regressions(current: Scores, baseline: Scores, max_drop: Mapping[str, float]) -> list[str]:
    problems = []
    for name, before in sorted(baseline.items()):
        for metric, limit in max_drop.items():
            old, new = before.get(metric), current.get(name, {}).get(metric)
            if old is None:
                continue
            if new is None:
                problems.append(f"{name}: {metric} is missing (baseline {old:.3f})")
            elif old - new > limit + EPSILON:
                problems.append(f"{name}: {metric} fell {old:.3f} -> {new:.3f} "
                                f"(allowed drop {limit:.2f})")
    return problems
