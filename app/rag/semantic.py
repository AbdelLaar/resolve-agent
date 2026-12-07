"""Embedding and hybrid retrieval: same `search()` contract as the BM25 KnowledgeBase.

- embedding: rank chunks by cosine similarity, so "receipt" can find "invoice".
- hybrid: merge the BM25 and embedding rankings with reciprocal rank fusion (RRF).

Vectors live in memory: about 20 chunks don't need a vector database. If the embedding
server is unreachable, search falls back to BM25, so retrieval degrades but never fails.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable

from app.rag.store import Chunk, KnowledgeBase

log = logging.getLogger(__name__)

Embedder = Callable[[list[str]], list[list[float]]]


def ollama_embedder(base_url: str, model: str) -> Embedder:
    import openai

    client = openai.OpenAI(base_url=base_url, api_key="not-needed-for-local-servers", max_retries=0, timeout=15)

    def embed(texts: list[str]) -> list[list[float]]:
        return [d.embedding for d in client.embeddings.create(model=model, input=texts).data]

    return embed


def _unit(v: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def rrf(rankings: list[list[str]], k: int = 60) -> dict[str, float]:
    """Reciprocal rank fusion: each ranking gives an item 1 / (k + rank) points.
    Only positions count, because BM25 scores and cosine similarities aren't comparable."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1 / (k + rank)
    return scores


class SemanticKnowledgeBase(KnowledgeBase):
    def __init__(
        self,
        chunks: list[Chunk],
        embed: Embedder,
        *,
        hybrid: bool = False,
        min_similarity: float = 0.5,  # below this a chunk counts as off-topic; specific to the embedding model
        fallback: bool = True,
    ) -> None:
        super().__init__(chunks)
        self._embed, self.hybrid = embed, hybrid
        self.min_similarity, self.fallback = min_similarity, fallback
        self._vectors: list[list[float]] | None = None  # computed on first search

    def _by_meaning(self, query: str) -> list[tuple[float, Chunk]]:
        # nomic-embed-text is trained with these task prefixes.
        if self._vectors is None:
            texts = [f"search_document: {c.source} {c.text}" for c in self.chunks]
            self._vectors = [_unit(v) for v in self._embed(texts)]
        q = _unit(self._embed([f"search_query: {query}"])[0])
        scored = [
            (sum(a * b for a, b in zip(q, v, strict=True)), c) for v, c in zip(self._vectors, self.chunks, strict=True)
        ]
        return sorted((x for x in scored if x[0] >= self.min_similarity), key=lambda x: x[0], reverse=True)

    def search(self, query: str, top_k: int = 3, min_score: float = 1.0) -> list[dict]:
        try:
            ranked = self._by_meaning(query)
        except Exception as e:
            if not self.fallback:
                raise
            log.warning("embedding search failed, using BM25", extra={"error": f"{type(e).__name__}: {e}"})
            return super().search(query, top_k, min_score)
        if self.hybrid:
            keyword = [r["source"] for r in super().search(query, 10, min_score)]
            scores = rrf([keyword, [c.source for _, c in ranked[:10]]])
            by_source = {c.source: c for c in self.chunks}
            ranked = [(scores[s], by_source[s]) for s in sorted(scores, key=scores.__getitem__, reverse=True)]
        return [{"source": c.source, "score": round(s, 4), "text": c.text} for s, c in ranked[:top_k]]
