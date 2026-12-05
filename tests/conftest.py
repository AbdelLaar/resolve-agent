import os

import pytest

os.environ.setdefault("LLM_PROVIDERS", "mock")
os.environ.setdefault("DB_PATH", ":memory:")

from app.agent.orders import OrderStore  # noqa: E402
from app.agent.workflow import SupportWorkflow  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.llm import LLMRouter  # noqa: E402
from app.llm.mock import MockProvider  # noqa: E402
from app.rag import KnowledgeBase  # noqa: E402
from app.storage import Store  # noqa: E402


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def kb(settings):
    return KnowledgeBase.from_dir(settings.kb_dir)


@pytest.fixture
def store():
    return Store(":memory:")


@pytest.fixture
def workflow(settings, kb, store):
    return SupportWorkflow(LLMRouter([MockProvider()]), kb, OrderStore.from_file(settings.orders_path), store, settings)
