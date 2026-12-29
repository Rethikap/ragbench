"""BM25 keyword search over one chunk set.

Dense vectors blur rare literal strings such as "p-tau217" or "GFAP", and those
strings are often what a biomarker question turns on. BM25 matches them exactly.

Small enough (about 1,800 chunks per arm) to build in memory at query time, so
there is no index on disk to go stale. No stemming and no stopword list: IDF
already pushes common words towards zero.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Sequence

import numpy as np

# Letters and digits in any script, so "Aβ42" survives. A hyphen splits:
# "p-tau217" becomes "p" and "tau217" in the question and the chunk alike.
TERM = re.compile(r"[^\W_]+")


def terms(text: str) -> list[str]:
    return TERM.findall(text.casefold())


class BM25Index:
    """Okapi BM25 with the non-negative (Lucene) IDF."""

    def __init__(
        self, ids: Sequence[str], texts: Sequence[str], k1: float = 1.2, b: float = 0.75
    ) -> None:
        if len(ids) != len(texts):
            raise ValueError(f"{len(ids)} ids for {len(texts)} texts")
        if k1 < 0 or not 0 <= b <= 1:
            raise ValueError(f"k1 must be >= 0 and b in [0, 1]; got k1={k1}, b={b}")
        self.ids = list(ids)
        counts = [Counter(terms(text)) for text in texts]
        lengths = np.array([sum(count.values()) for count in counts], dtype=float)
        mean = float(lengths.mean()) if len(lengths) else 0.0
        norm = k1 * (1 - b + b * lengths / mean) if mean else np.full(len(lengths), k1)

        postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for position, count in enumerate(counts):
            for term, frequency in count.items():
                postings[term].append((position, frequency))

        # Each term's contribution to each chunk is fixed, so it is computed once.
        self._weights: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for term, entries in postings.items():
            rows = np.array([row for row, _ in entries])
            tf = np.array([frequency for _, frequency in entries], dtype=float)
            idf = math.log(1 + (len(self.ids) - len(rows) + 0.5) / (len(rows) + 0.5))
            self._weights[term] = (rows, idf * tf * (k1 + 1) / (tf + norm[rows]))

    def search(self, question: str, depth: int) -> list[tuple[str, float]]:
        """Up to ``depth`` candidates, best first. A chunk sharing no term with
        the question is not a candidate, so the list may be shorter."""
        scores = np.zeros(len(self.ids))
        for term in terms(question):
            if term in self._weights:
                rows, weights = self._weights[term]
                scores[rows] += weights
        # Stable sort: equal scores keep chunk order, so a re-run is identical.
        order = np.argsort(-scores, kind="stable")[:depth]
        return [(self.ids[row], float(scores[row])) for row in order if scores[row] > 0]
