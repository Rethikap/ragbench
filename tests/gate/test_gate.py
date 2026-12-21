"""The gate, against the real committed run and against damaged copies of it.

A gate that has only ever been seen to pass proves nothing, so each test breaks
one thing in a copy and expects the gate to name it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from ragbench.cli.__main__ import main
from ragbench.config import resolve_config, run_dir
from ragbench.gate.checks import load_plan, regressions

ROOT = Path(__file__).resolve().parents[2]
CELL = "recursive-bge-rerank_on"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A disposable copy of configs/ and the current run."""
    configs = tmp_path / "configs"
    shutil.copytree(ROOT / "configs", configs)
    current = run_dir(resolve_config(configs / "base.yaml"), ROOT / "runs")
    baseline = ROOT / "runs" / load_plan(configs)["baseline_run"]
    for source in {current, baseline}:
        shutil.copytree(source, tmp_path / "runs" / source.name)
    return tmp_path


def _current(project: Path) -> Path:
    return run_dir(resolve_config(project / "configs" / "base.yaml"), project / "runs")


def _gate(project: Path) -> int:
    return main(
        ["gate", "--config", str(project / "configs" / "base.yaml"),
         "--runs-root", str(project / "runs")]
    )


def _edit_first(path: Path, **changes: Any) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[0] = json.dumps({**json.loads(lines[0]), **changes})
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")


def test_the_committed_run_passes(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _gate(project) == 0
    assert "PASSED" in capsys.readouterr().out


def test_an_edited_prompt_fails_until_it_is_rescored(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = project / "configs" / "base.yaml"
    text = base.read_text(encoding="utf-8")
    assert "prompt_template_id: v1" in text
    base.write_text(
        text.replace("prompt_template_id: v1", "prompt_template_id: v2", 1), encoding="utf-8"
    )
    assert _gate(project) == 1
    assert "no scored results" in capsys.readouterr().out


def test_a_changed_answer_invalidates_its_judgement(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _edit_first(_current(project) / "generate" / f"{CELL}.jsonl", answer="Something else.")
    assert _gate(project) == 1
    assert "judgement scored a different answer" in capsys.readouterr().out


def test_a_changed_verdict_no_longer_matches_the_report(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first judgement is `incorrect`; flattering it must not go unnoticed."""
    _edit_first(_current(project) / "judge" / f"{CELL}.jsonl", verdict="correct")
    assert _gate(project) == 1
    assert "does not match the raw judgements" in capsys.readouterr().out


def test_a_missing_judgement_is_counted(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _current(project) / "judge" / f"{CELL}.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    assert _gate(project) == 1
    assert "expected 40 judgements" in capsys.readouterr().out


def test_a_stale_retrieval_report_is_caught(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _edit_first(_current(project) / "retrieve" / f"{CELL}.jsonl", tokens_used=1)
    assert _gate(project) == 1
    assert "retrieval report is out of date" in capsys.readouterr().out


def test_a_missing_baseline_fails_rather_than_passing_by_default(project: Path) -> None:
    gate = project / "configs" / "gate.yaml"
    current = _current(project).name
    text = gate.read_text(encoding="utf-8")
    baseline = load_plan(project / "configs")["baseline_run"]
    gate.write_text(text.replace(baseline, "000000000000"), encoding="utf-8")
    assert _current(project).name == current, "gate.yaml must not reach the run id"
    assert _gate(project) == 1


def test_a_better_baseline_makes_the_gate_fail_end_to_end(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The current run measured against a baseline that beat it by 15 points."""
    better = project / "runs" / "better"
    shutil.copytree(_current(project), better)
    report = json.loads((better / "judge_report.json").read_text(encoding="utf-8"))
    for config in report["configs"]:
        if config["config"] == CELL:
            config["correct_rate"] += 0.15
    (better / "judge_report.json").write_text(json.dumps(report), encoding="utf-8")
    gate = project / "configs" / "gate.yaml"
    baseline = load_plan(project / "configs")["baseline_run"]
    gate.write_text(
        gate.read_text(encoding="utf-8").replace(baseline, "better"), encoding="utf-8"
    )
    assert _gate(project) == 1
    assert f"{CELL}: correct_rate fell" in capsys.readouterr().out


def test_an_unquoted_numeric_run_id_is_refused(project: Path) -> None:
    (project / "configs" / "gate.yaml").write_text(
        "gate:\n  baseline_run: 123456789012\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="quotes"):
        load_plan(project / "configs")


@pytest.mark.parametrize(("new", "fails"), [(0.85, False), (0.70, False), (0.65, True)])
def test_the_limit_itself_passes_and_one_more_question_fails(new: float, fails: bool) -> None:
    found = regressions({"a": {"m": new}}, {"a": {"m": 0.80}}, {"m": 0.10})
    assert bool(found) is fails


def test_a_metric_that_disappears_is_a_failure() -> None:
    assert regressions({"a": {}}, {"a": {"m": 0.8}}, {"m": 0.1})
