"""Retrieval eval: is the right section among the top 3 results (recall@3)?

python -m evals.run_retrieval                          # BM25, offline
python -m evals.run_retrieval bm25 embedding hybrid    # compare (needs Ollama + nomic-embed-text)
"""

import json
import sys
from pathlib import Path

from app.config import get_settings
from app.rag import KnowledgeBase, build_kb

CASES = Path(__file__).parent / "retrieval_cases.json"


def evaluate(name: str, kb: KnowledgeBase, cases: list[dict]) -> None:
    hits = first = 0
    for case in cases:
        sources = [r["source"] for r in kb.search(case["query"], top_k=3)]
        first += sources[:1] == [case["expected"]]
        if case["expected"] in sources:
            hits += 1
        else:
            print(f"MISS ({name}): {case['query']} -> {sources}")
    n = len(cases)
    print(f"{name}: recall@3 {hits}/{n} = {hits / n:.0%}, recall@1 {first}/{n} = {first / n:.0%}\n")


def main() -> None:
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    for name in sys.argv[1:] or ["bm25"]:
        # No fallback here: a stopped embedding server must fail the eval, not report BM25's score.
        evaluate(name, build_kb(get_settings(), name, fallback=False), cases)


if __name__ == "__main__":
    main()
