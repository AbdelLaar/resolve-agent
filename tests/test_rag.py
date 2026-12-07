import pytest

from app.rag.semantic import SemanticKnowledgeBase, rrf
from app.rag.store import Chunk, KnowledgeBase, chunk_markdown, tokenize


def test_chunking_one_section_per_heading():
    chunks = chunk_markdown("x.md", "# Title\n\n## A\nalpha text\n\n## B\nbeta text\n")
    assert [c.source for c in chunks] == ["x.md > A", "x.md > B"]
    assert chunks[0].text == "Title: alpha text"


def test_tokenize_drops_stopwords_and_stems():
    assert tokenize("How do I get my refunds?") == ["get", "refund"]


def test_search_finds_relevant_policy(kb):
    top = kb.search("How long does standard shipping take?")[0]
    assert top["source"] == "shipping.md > How long delivery takes"


def test_search_returns_nothing_for_off_topic(kb):
    assert kb.search("who will win the football world cup") == []


CHUNKS = [Chunk("1", "a.md > Invoices", "vat invoice"), Chunk("2", "a.md > Parcels", "lost parcel")]


def fake_embed(texts):
    """Two 'meanings': paperwork and delivery. Anything else points in a third direction."""
    groups = [("invoice", "receipt"), ("parcel", "package")]
    return [[*(float(any(w in t for w in g)) for g in groups), 0.1] for t in texts]


def test_embedding_search_matches_meaning_where_bm25_finds_nothing():
    assert KnowledgeBase(CHUNKS).search("receipt", min_score=0.1) == []
    results = SemanticKnowledgeBase(CHUNKS, fake_embed).search("receipt")
    assert [r["source"] for r in results] == ["a.md > Invoices"]  # the parcel chunk is below min_similarity


def test_rrf_rewards_items_ranked_by_both_lists():
    scores = rrf([["a", "b"], ["c", "b"]])
    assert max(scores, key=scores.__getitem__) == "b"


def test_embedding_outage_falls_back_to_bm25_unless_disabled(kb):
    def down(texts):
        raise ConnectionError("embedding server is down")

    query = "How long does standard shipping take?"
    assert SemanticKnowledgeBase(kb.chunks, down).search(query) == kb.search(query)
    with pytest.raises(ConnectionError):
        SemanticKnowledgeBase(kb.chunks, down, fallback=False).search(query)
