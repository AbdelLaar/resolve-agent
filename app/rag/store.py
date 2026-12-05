"""Retrieval: chunk the knowledge base, index it, search it.

We use BM25 (classic keyword ranking) implemented in ~40 lines, so the RAG pipeline is
fully transparent and needs no embedding API or vector database. That is a legitimate
production choice for small, keyword-heavy corpora like support policies, and a
great baseline: if a fancier retriever can't beat BM25 on your eval set, don't ship it.

Upgrade path (see ADR-003 in docs/ARCHITECTURE.md): embeddings + a vector store
(pgvector, Vertex AI Vector Search, OpenSearch), hybrid BM25+vector with reciprocal
rank fusion, then a reranker. The `search()` contract stays the same.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

STOPWORDS = frozenset(
    (
        "a an and are as at be but by can do does for from has have how i if in is it its me my of on or our "
        "so that the their there this to was we what when where which who why will with you your please hi "
        "hello thanks thank"
    ).split()
)
TOKEN_RE = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    tokens = [t for t in TOKEN_RE.findall(text.lower()) if t not in STOPWORDS and len(t) > 1]
    # Tiny stemmer: "refunds" -> "refund", "charged" -> "charg"... good enough for a baseline.
    return [re.sub(r"(ing|ed|es|s)$", "", t) if len(t) > 4 else t for t in tokens]


@dataclass
class Chunk:
    id: str
    source: str  # "returns-refunds.md > Return window"
    text: str


def chunk_markdown(doc_name: str, text: str) -> list[Chunk]:
    """Split on '## ' headings: one policy section per chunk keeps chunks self-contained."""
    title_match = re.search(r"^# (.+)$", text, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else doc_name
    chunks = []
    for i, section in enumerate(re.split(r"^## ", text, flags=re.MULTILINE)[1:]):
        heading, _, body = section.partition("\n")
        body = " ".join(body.split())
        if body:
            chunks.append(Chunk(f"{doc_name}#{i}", f"{doc_name} > {heading.strip()}", f"{title}: {body}"))
    return chunks


class KnowledgeBase:
    def __init__(self, chunks: list[Chunk], k1: float = 1.5, b: float = 0.75) -> None:
        self.chunks = chunks
        self.k1, self.b = k1, b
        self._docs = [Counter(tokenize(c.source + " " + c.text)) for c in chunks]
        self._lens = [sum(d.values()) for d in self._docs]
        self._avg_len = sum(self._lens) / max(1, len(self._lens))
        df: Counter[str] = Counter()
        for d in self._docs:
            df.update(d.keys())
        n = len(chunks)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    @classmethod
    def from_dir(cls, path: Path) -> KnowledgeBase:
        chunks: list[Chunk] = []
        for f in sorted(path.glob("*.md")):
            chunks += chunk_markdown(f.name, f.read_text(encoding="utf-8"))
        return cls(chunks)

    def search(self, query: str, top_k: int = 3, min_score: float = 1.0) -> list[dict]:
        q = tokenize(query)
        scored = []
        for chunk, doc, length in zip(self.chunks, self._docs, self._lens, strict=True):
            score = 0.0
            for term in q:
                tf = doc.get(term, 0)
                if tf:
                    norm = tf + self.k1 * (1 - self.b + self.b * length / self._avg_len)
                    score += self._idf[term] * tf * (self.k1 + 1) / norm
            if score >= min_score:
                scored.append((score, chunk))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"source": c.source, "score": round(s, 2), "text": c.text} for s, c in scored[:top_k]]
