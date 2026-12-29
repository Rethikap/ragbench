"""Hybrid search: BM25 and dense retrieval, merged by reciprocal rank fusion.

A follow-up to the thesis factorial, kept outside it. The frozen 8 cells, their
run id and their results are untouched; this writes to its own directory.

The query path is :func:`~.pipeline.retrieve_one`, unmodified. Only the thing it
searches changes, so reranking and the 2,000-token fill (I1) are the same code
for all three modes and cannot drift apart.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from ..cache_keys import chunk_set_key, index_key, run_key
from ..chunking.pipeline import arm_params as chunking_params
from ..chunking.pipeline import load_chunks
from ..config import ConfigError, chunk_set_dir, index_dir
from ..embedding.base import arm_params as embedding_params
from ..embedding.base import build_embedder
from ..gold.freeze import GOLD_SET_FILENAME, verify_frozen
from ..hashing import stable_hash
from ..index.store import ChromaStore, VectorStore
from ..jsonl import append_jsonl, read_jsonl
from ..tokenizers import load_tokenizer
from .lexical import BM25Index
from .pipeline import retrieve_one
from .rerank import build_reranker

HYBRID_FILENAME = "hybrid.yaml"
MODES = ("dense", "bm25", "hybrid")

Hits = list[tuple[str, float]]
Progress = Callable[[str], None] | None


def load_study(configs_dir: Path) -> dict[str, Any]:
    path = Path(configs_dir) / HYBRID_FILENAME
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    study = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("hybrid")
    if not isinstance(study, dict):
        raise ConfigError(f"{path}: missing top-level 'hybrid:' mapping")
    unknown = set(study.get("modes", [])) - set(MODES)
    if unknown or not study.get("modes"):
        raise ConfigError(f"{path}: modes must be drawn from {MODES}; got {study.get('modes')}")
    return study


def study_dir(resolved: dict[str, Any], study: dict[str, Any], root: Path) -> Path:
    """Named after both configs, so changing either starts a fresh directory."""
    return Path(root) / f"hybrid-{stable_hash({'thesis': run_key(resolved), 'study': study})}"


def cell_name(mode: str, chunking: str, rerank: str) -> str:
    return f"{mode}-{chunking}-rerank_{rerank}"


def cell_path(directory: Path, mode: str, chunking: str, rerank: str) -> Path:
    return Path(directory) / "retrieve" / f"{cell_name(mode, chunking, rerank)}.jsonl"


def reciprocal_rank_fusion(rankings: Sequence[Hits], k: int = 60) -> Hits:
    """Score each chunk by the sum of 1 / (k + rank) over the lists it is in.

    Ranks rather than scores, because a BM25 score and a cosine similarity are
    on different scales and any weighting between them would need tuning.
    """
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, (identifier, _) in enumerate(ranking, start=1):
            scores[identifier] = scores.get(identifier, 0.0) + 1.0 / (k + rank)
    # sorted() is stable: ties keep the order of the first list given.
    return sorted(scores.items(), key=lambda item: -item[1])


class NoEmbedder:
    """For BM25 alone. It uses no vector, so its latency must not include one."""

    def encode_queries(self, texts: Sequence[str]) -> np.ndarray:
        return np.zeros((len(texts), 1), dtype=np.float32)


class ModeSearch:
    """One question's search, shaped like the store ``retrieve_one`` expects."""

    def __init__(
        self,
        mode: str,
        question: str,
        store: VectorStore | None,
        bm25: BM25Index | None,
        rrf_k: int,
    ) -> None:
        self.mode, self.question, self.store = mode, question, store
        self.bm25, self.rrf_k = bm25, rrf_k

    def search(self, vector: np.ndarray, depth: int) -> Hits:
        if self.mode == "dense":
            return self.store.search(vector, depth)
        if self.mode == "bm25":
            return self.bm25.search(self.question, depth)
        rankings = [self.store.search(vector, depth), self.bm25.search(self.question, depth)]
        # Cut back to depth, so the reranker reads the same number of chunks in
        # every mode and a gain cannot come from a deeper pool.
        return reciprocal_rank_fusion(rankings, self.rrf_k)[:depth]


def run_study(
    resolved: dict[str, Any],
    study: dict[str, Any],
    configs_dir: Path,
    data_root: Path,
    directory: Path,
    modes: Sequence[str] | None = None,
    rerank_levels: Sequence[str] | None = None,
    on_progress: Progress = None,
) -> list[Path]:
    """Run every (mode, chunking, rerank) cell. Resumable per question."""
    modes = list(modes or study["modes"])
    rerank_levels = list(rerank_levels or resolved["factors"]["rerank"])
    retrieval = resolved["base"]["retrieval"]
    digest = str(resolved["corpus"].get("manifest_sha", ""))
    queries = verify_frozen(
        Path(configs_dir) / GOLD_SET_FILENAME, str(resolved["gold"].get("gold_set_sha", ""))
    )
    tokenizer = load_tokenizer(
        retrieval["budget_tokenizer_id"], retrieval["budget_tokenizer_revision"]
    )
    embed_params = embedding_params(resolved, study["embedding"])
    needs_vectors = any(mode != "bm25" for mode in modes)
    embedder = build_embedder(embed_params) if needs_vectors else None
    rerankers = {}
    for level in rerank_levels:
        params = {**resolved["base"]["rerank"], **resolved["factors"]["rerank"][level]}
        rerankers[level] = build_reranker(bool(params.get("enabled")), params)

    paths: list[Path] = []
    for chunking in resolved["factors"]["chunking"]:
        chunk_set_id = chunk_set_key(digest, chunking_params(resolved, chunking))
        chunks = load_chunks(chunk_set_dir(chunk_set_id, data_root))
        by_id = {chunk.chunk_id: chunk for chunk in chunks}
        cost = {chunk.chunk_id: tokenizer.count(chunk.text) for chunk in chunks}
        bm25 = BM25Index(
            [chunk.chunk_id for chunk in chunks],
            [chunk.text for chunk in chunks],
            **study["bm25"],
        )
        store = None
        if needs_vectors:
            identifier = index_key(
                chunk_set_id,
                str(embed_params["model_id"]),
                str(embed_params.get("model_revision") or ""),
                embed_params.get("adapter_id"),
                embed_params.get("adapter_revision"),
            )
            target = index_dir(identifier, data_root)
            if not (target / "index.json").is_file():
                raise ValueError(f"index {identifier} not built; run `ragbench index` first")
            store = ChromaStore(target / "chroma", identifier)

        # Untimed warm-up. The first call loads the index and the model graph,
        # which is start-up cost rather than query latency.
        if store is not None:
            warm = embedder.encode_queries([queries[0].question])[0]
            store.search(warm, int(retrieval["depth"]))

        for mode in modes:
            for level in rerank_levels:
                path = cell_path(directory, mode, chunking, level)
                done = {record["query_id"] for record in read_jsonl(path)}
                for position, query in enumerate(queries, start=1):
                    if query.query_id in done:
                        continue
                    result = retrieve_one(
                        query,
                        NoEmbedder() if mode == "bm25" else embedder,
                        ModeSearch(mode, query.question, store, bm25, int(study["rrf_k"])),
                        by_id,
                        rerankers[level],
                        cost,
                        int(retrieval["depth"]),
                        int(retrieval["context_token_budget"]),
                        str(retrieval["fill_policy"]),
                    )
                    append_jsonl(path, result.to_dict())
                    if on_progress:
                        name = cell_name(mode, chunking, level)
                        on_progress(f"{name}: {position}/{len(queries)} queries")
                paths.append(path)
    return paths
