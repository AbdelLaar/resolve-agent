from app.config import Settings
from app.rag.store import KnowledgeBase

RETRIEVERS = ("bm25", "embedding", "hybrid")


def build_kb(s: Settings, retriever: str | None = None, *, fallback: bool = True) -> KnowledgeBase:
    """Build the retriever named in RETRIEVER (or the given one)."""
    mode = retriever or s.retriever
    if mode not in RETRIEVERS:
        raise ValueError(f"unknown retriever '{mode}', expected one of {RETRIEVERS}")
    kb = KnowledgeBase.from_dir(s.kb_dir)
    if mode == "bm25":
        return kb
    from app.rag.semantic import SemanticKnowledgeBase, ollama_embedder

    embed = ollama_embedder(s.ollama_base_url, s.embedding_model)
    return SemanticKnowledgeBase(kb.chunks, embed, hybrid=mode == "hybrid", fallback=fallback)


__all__ = ["RETRIEVERS", "KnowledgeBase", "build_kb"]
