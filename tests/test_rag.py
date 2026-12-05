from app.rag.store import chunk_markdown, tokenize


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
