from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Tagging-owned tables go to a scratch file so pytest never writes into db/tagging.db.
# The Cortico snapshot stays the real, read-only one.
os.environ.setdefault("TAGGING_DB_PATH", os.path.join(tempfile.mkdtemp(), "test_tagging.db"))
# Same for embedding vectors, so pytest never writes into data/embeddings.
os.environ.setdefault("TAGGING_EMBEDDINGS_DIR", os.path.join(tempfile.mkdtemp(), "embeddings"))
# And for topic pipeline runs and their read cache.
os.environ.setdefault("TAGGING_TOPICS_DIR", os.path.join(tempfile.mkdtemp(), "topics"))

import pytest  # noqa: E402

from app import models  # noqa: E402, F401  registers tables on Base
from app.db import Base, tagging_engine  # noqa: E402


@pytest.fixture(autouse=True, scope="session")
def _create_tagging_tables():
    Base.metadata.create_all(bind=tagging_engine)


@pytest.fixture(autouse=True)
def _no_live_jev(monkeypatch):
    """A background run a test didn't fake fails instead of calling TypeSafe. Tests that fake
    Jev set search_run.HttpJevClient again, which wins."""
    from app.services import search_run

    def refuse():
        raise RuntimeError("Tests never call the live Jev API; fake search_run.HttpJevClient.")

    monkeypatch.setattr(search_run, "HttpJevClient", refuse)


@pytest.fixture(autouse=True)
def _no_live_embeddings(monkeypatch):
    """An automatic re-embed a test didn't fake fails (and the code stays stale) instead of
    calling OpenAI. Tests that need it to succeed set embeddings.OpenAIEmbeddingClient again."""
    from app.services import embeddings

    def refuse(**kwargs):
        raise RuntimeError("Tests never call the live embeddings API; fake embeddings.OpenAIEmbeddingClient.")

    monkeypatch.setattr(embeddings, "OpenAIEmbeddingClient", refuse)
