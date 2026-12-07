from __future__ import annotations

import os
import secrets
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

# Postgres mode: with TAGGING_TEST_PG_URL set, Tagging-owned tables go to a fresh schema on
# that server, dropped at the end of the session. Cortico stays the SQLite snapshot.
_PG_URL = os.environ.get("TAGGING_TEST_PG_URL")
if _PG_URL:
    from sqlalchemy import create_engine, text

    os.environ["TAGGING_TEST_PG_SCHEMA"] = f"t_test_{secrets.token_hex(6)}"
    # libpq tags this run's connections, so teardown can end any a test leaked.
    os.environ["PGAPPNAME"] = os.environ["TAGGING_TEST_PG_SCHEMA"]
    _admin_engine = create_engine(_PG_URL)
    with _admin_engine.begin() as _conn:
        _conn.execute(text(f'CREATE SCHEMA "{os.environ["TAGGING_TEST_PG_SCHEMA"]}"'))

import pytest  # noqa: E402

from app import models  # noqa: E402, F401  registers tables on Base
from app.db import create_tagging_tables, pg_test_schema, tagging_engine  # noqa: E402


@pytest.fixture(autouse=True, scope="session")
def _create_tagging_tables():
    create_tagging_tables()
    yield
    schema = pg_test_schema()
    if schema:
        tagging_engine.dispose()
        with _admin_engine.begin() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE application_name = :name AND pid <> pg_backend_pid()"
                ),
                {"name": schema},
            )
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        _admin_engine.dispose()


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


@pytest.fixture
def ws(monkeypatch):
    """Stand-ins for the admin and cortico schemas and a uniquely named app role, so nothing
    collides with a real setup. Everything the test made is dropped afterwards. Postgres only."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    from app.models_admin import SharedNames
    from app.services import workspaces

    suffix = secrets.token_hex(4)
    role, password = f"tagging_app_{suffix}", secrets.token_hex(12)
    names = SharedNames(admin=f"adm_{suffix}", cortico=f"cor_{suffix}", app_role=role)
    monkeypatch.setattr(workspaces, "DEFAULT_NAMES", names)
    engine = create_engine(_PG_URL)
    app_engines: list = []

    def app_engine(**kwargs):
        url = make_url(_PG_URL).set(username=role, password=password)
        engine_ = create_engine(url, **kwargs)
        app_engines.append(engine_)
        return engine_

    workspaces.setup_database(engine, role, password)
    try:
        yield engine, names, role, app_engine
    finally:
        for engine_ in app_engines:
            engine_.dispose()
        with engine.begin() as conn:
            tester_schemas = conn.execute(text(f'SELECT schema_name FROM "{names.admin}".tester')).scalars().all()
            for schema in tester_schemas:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            conn.execute(text(f'DROP SCHEMA "{names.admin}" CASCADE'))
            conn.execute(text(f'DROP SCHEMA "{names.cortico}" CASCADE'))
            conn.execute(text(f'DROP OWNED BY "{role}"'))
            conn.execute(text(f'DROP ROLE "{role}"'))
        engine.dispose()
