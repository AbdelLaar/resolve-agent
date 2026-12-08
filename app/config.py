"""Twelve-factor configuration: everything comes from environment variables.

The same container image runs locally, in Docker Compose, on Kubernetes (Helm) and on
Cloud Run (Terraform). Only the environment differs, never the code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    # Ordered provider chain. The router tries them left to right (fallback).
    llm_providers: list[str]
    anthropic_model: str
    anthropic_effort: str | None
    openai_model: str
    vertex_model: str
    vertex_project: str | None
    vertex_location: str
    gemini_api_key: str | None
    gemini_model: str
    ollama_model: str
    ollama_base_url: str
    # Retrieval
    retriever: str
    embedding_model: str
    # Agent behaviour
    max_agent_steps: int
    max_conversation_turns: int
    ticket_time_budget_s: float
    max_tool_result_chars: int
    refund_auto_approve_limit: float
    # Security
    api_keys: list[str]
    rate_limit_per_minute: int
    # Storage
    db_path: str
    kb_dir: Path
    orders_path: Path
    log_level: str


@lru_cache
def get_settings() -> Settings:
    effort = os.getenv("ANTHROPIC_EFFORT", "medium").strip() or None
    return Settings(
        llm_providers=_list("LLM_PROVIDERS", "mock"),
        anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5"),
        anthropic_effort=None if effort == "none" else effort,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-5-mini"),
        vertex_model=os.getenv("VERTEX_MODEL", "gemini-2.5-flash"),
        vertex_project=os.getenv("GOOGLE_CLOUD_PROJECT"),
        vertex_location=os.getenv("VERTEX_LOCATION", "global"),
        # Free tier via a Google AI Studio API key (no Vertex / GCP project needed).
        gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
        # 3B fits an 8 GB laptop on CPU. Use qwen2.5:7b or larger if you have 16 GB+ RAM or a GPU.
        ollama_model=os.getenv("OLLAMA_MODEL", "qwen2.5:3b"),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        retriever=os.getenv("RETRIEVER", "bm25").strip().lower(),
        embedding_model=os.getenv("EMBEDDING_MODEL", "nomic-embed-text"),
        max_agent_steps=int(os.getenv("MAX_AGENT_STEPS", "6")),
        max_conversation_turns=int(os.getenv("MAX_CONVERSATION_TURNS", "10")),
        # Wall-clock budget for all model calls of one ticket; past it, stop retrying and escalate.
        ticket_time_budget_s=float(os.getenv("TICKET_TIME_BUDGET_S", "30")),
        max_tool_result_chars=int(os.getenv("MAX_TOOL_RESULT_CHARS", "4000")),
        refund_auto_approve_limit=float(os.getenv("REFUND_AUTO_APPROVE_LIMIT", "50")),
        api_keys=_list("API_KEYS", ""),
        rate_limit_per_minute=int(os.getenv("RATE_LIMIT_PER_MINUTE", "30")),
        db_path=os.getenv("DB_PATH", str(BASE_DIR / "resolve.db")),
        kb_dir=Path(os.getenv("KB_DIR", str(BASE_DIR / "app" / "data" / "kb"))),
        orders_path=Path(os.getenv("ORDERS_PATH", str(BASE_DIR / "app" / "data" / "orders.json"))),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
    )
