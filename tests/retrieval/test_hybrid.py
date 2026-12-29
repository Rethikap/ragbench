"""BM25, rank fusion, and the promise that the thesis run is left alone."""

from __future__ import annotations

from pathlib import Path

import pytest

from ragbench.cache_keys import run_key
from ragbench.config import resolve_config
from ragbench.embedding.standin import HashingEmbedder
from ragbench.index.store import MemoryStore
from ragbench.report.hybrid import _compare_all
from ragbench.retrieval.hybrid import (
    ModeSearch,
    NoEmbedder,
    load_study,
    reciprocal_rank_fusion,
    study_dir,
)
from ragbench.retrieval.lexical import BM25Index, terms
from ragbench.retrieval.pipeline import retrieve_one
from ragbench.retrieval.rerank import NoReranker
from ragbench.types import Chunk, GoldSpan, Query

CONFIGS = Path(__file__).parents[2] / "configs"
IDS = ["a", "b", "c", "d"]
TEXTS = [
    "plasma p-tau217 separates patients from controls",
    "plasma GFAP rises early in patients and in controls",
    "patients and controls were recruited in clinics",
    "gas chromatography of solvents",
]


def test_terms_keep_greek_letters_and_split_on_hyphens() -> None:
    assert terms("Plasma p-tau217 and Aβ42") == ["plasma", "p", "tau217", "and", "aβ42"]


def test_bm25_finds_the_rare_literal() -> None:
    hits = BM25Index(IDS, TEXTS).search("does tau217 differ in patients", 4)
    assert hits[0][0] == "a"


def test_bm25_matches_a_hand_calculation() -> None:
    """Two one-word documents, one match: idf = ln(1 + 1.5/1.5) = ln 2, and with
    tf = 1 at average length the tf part is (k1 + 1) / (1 + k1) = 1."""
    hits = BM25Index(["x", "y"], ["tau", "gfap"]).search("tau", 2)
    assert hits == [("x", pytest.approx(0.693147, abs=1e-6))]


def test_bm25_does_not_return_chunks_with_no_shared_term() -> None:
    assert BM25Index(IDS, TEXTS).search("zebrafish", 4) == []


def test_fusion_rewards_agreement_between_the_lists() -> None:
    fused = reciprocal_rank_fusion([[("a", 9.0), ("b", 8.0)], [("b", 0.9), ("c", 0.8)]], k=60)
    assert [identifier for identifier, _ in fused] == ["b", "a", "c"]
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)


def test_fusion_ignores_score_scale() -> None:
    small = [[("a", 0.2), ("b", 0.1)], [("b", 0.9)]]
    large = [[("a", 2000.0), ("b", 1.0)], [("b", 0.9)]]
    assert reciprocal_rank_fusion(small) == reciprocal_rank_fusion(large)


@pytest.mark.parametrize("mode", ["dense", "bm25", "hybrid"])
def test_every_mode_obeys_the_token_budget_and_the_pool_depth(mode: str) -> None:
    embedder = HashingEmbedder({"max_seq_tokens": 64, "dimension": 32})
    store = MemoryStore()
    store.add(IDS, embedder.encode_documents(TEXTS), TEXTS, [{}] * 4)
    chunks = {
        i: Chunk(i, "PMC1", n, t, len(t.split()), n * 100, n * 100 + len(t), ("R",), "0" * 64)
        for n, (i, t) in enumerate(zip(IDS, TEXTS, strict=True))
    }
    query = Query(
        query_id="q1", question="plasma tau217 in patients", reference_answer="x",
        gold=GoldSpan("PMC1", 0, 10, "R", 0, 40), verified=True,
    )
    result = retrieve_one(
        query,
        NoEmbedder() if mode == "bm25" else embedder,
        ModeSearch(mode, query.question, store, BM25Index(IDS, TEXTS), 60),
        chunks, NoReranker(), {i: c.n_tokens for i, c in chunks.items()}, 3, 14,
        "stop_at_overflow",
    )
    assert result.n_candidates <= 3
    assert result.tokens_used <= 14
    assert result.selected[0].chunk_id == "a"


def test_the_study_cannot_move_the_thesis_run(tmp_path: Path) -> None:
    resolved = resolve_config(CONFIGS / "base.yaml")
    assert "hybrid" not in resolved
    assert run_key(resolved) == "562c4bb23747"
    directory = study_dir(resolved, load_study(CONFIGS), tmp_path)
    assert directory.name.startswith("hybrid-")


def test_the_comparison_has_one_difference_per_question() -> None:
    def cell(mode: str, chunking: str, scores: list[float]) -> dict:
        rows = [{"span_coverage": s, "ndcg_at_10": s} for s in scores]
        return {"mode": mode, "chunking": chunking, "rerank": "off", "per_query": rows}

    out = _compare_all([
        cell("dense", "fixed", [0.0, 1.0, 1.0]), cell("hybrid", "fixed", [1.0, 1.0, 1.0]),
        cell("dense", "recursive", [0.0, 1.0, 1.0]), cell("hybrid", "recursive", [1.0, 1.0, 0.0]),
    ])["hybrid minus dense"]
    assert out["cells_averaged"] == 2
    assert out["span_coverage"]["mean_difference"] == pytest.approx((1.0 + 0.0 - 0.5) / 3)
    assert out["span_coverage"]["questions_better"] == 1
    assert out["span_coverage"]["questions_worse"] == 1
    # One usable p-value, corrected for the whole pre-specified family of six.
    row = out["span_coverage"]
    assert row["p_holm"] == pytest.approx(min(1.0, 6 * row["p_value"]))
