from __future__ import annotations

import os
import secrets
import threading

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError

from app.db import Base, CorticoSession, TaggingSession
from app.models import Codebook
from app.models_cortico import Highlight
from app.services import search_run
from app.tenant import current_schema, start_thread, tenant_key, use_schema

PG_URL = os.environ.get("TAGGING_TEST_PG_URL")
needs_pg = pytest.mark.skipif(not PG_URL, reason="needs TAGGING_TEST_PG_URL")


@pytest.fixture
def schemas():
    """Two fresh tester schemas with the tagging tables, on an engine whose pool holds one
    connection, so both schemas are read over the same pooled connection. Dropped afterwards."""
    suffix = secrets.token_hex(4)
    a, b = f"t_a_{suffix}", f"t_b_{suffix}"
    engine = create_engine(PG_URL, pool_size=1, max_overflow=0)
    for name in (a, b):
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{name}"'))
        Base.metadata.create_all(engine.execution_options(schema_translate_map={None: name}))
    try:
        yield engine, a, b
    finally:
        engine.dispose()
        cleanup = create_engine(PG_URL)
        with cleanup.begin() as conn:
            for name in (a, b):
                conn.execute(text(f'DROP SCHEMA "{name}" CASCADE'))
        cleanup.dispose()


def _codebooks(engine) -> int:
    with TaggingSession(bind=engine) as s:
        return s.scalar(select(func.count()).select_from(Codebook))


@needs_pg
def test_search_path_isolates_schemas(schemas):
    engine, a, b = schemas
    with use_schema(a):
        with TaggingSession(bind=engine) as s:
            s.add(Codebook(name="A codebook"))
            s.commit()
        assert _codebooks(engine) == 1
    with use_schema(b):
        assert _codebooks(engine) == 0
    with use_schema(a):
        assert _codebooks(engine) == 1


@needs_pg
def test_search_path_does_not_outlive_the_transaction(schemas):
    engine, a, _ = schemas
    with use_schema(a):
        with TaggingSession(bind=engine) as s:
            s.execute(text("SELECT 1"))
    with engine.connect() as conn:
        assert a not in conn.execute(text("SHOW search_path")).scalar()


@needs_pg
def test_cortico_session_is_read_only_in_the_tester_schema(schemas):
    engine, a, _ = schemas
    with use_schema(a):
        with CorticoSession(bind=engine) as s:
            assert s.execute(text("SHOW search_path")).scalar() == f"{a}, public"
            with pytest.raises(DBAPIError, match="read-only"):
                s.execute(text("CREATE TABLE should_not_exist (id int)"))


def test_cortico_session_unchanged_in_sqlite_under_a_schema():
    with use_schema("t_a"), CorticoSession() as s:
        assert s.scalar(select(func.count()).select_from(Highlight)) > 0


def test_bad_schema_name_rejected():
    with pytest.raises(ValueError):
        with use_schema('t_a"; drop'):
            pass
    assert current_schema.get() is None


def test_use_schema_resets_and_tenant_key():
    assert tenant_key() == "local"
    with use_schema("t_a"):
        assert tenant_key() == "t_a"
    assert current_schema.get() is None and tenant_key() == "local"


def test_thread_keeps_schema():
    seen: list[str | None] = []
    with use_schema("t_a"):
        thread = start_thread(lambda: seen.append(current_schema.get()), name="tenant-test")
    thread.join(5)
    assert thread.daemon
    assert seen == ["t_a"]


def test_cancel_scoped_by_tenant(monkeypatch):
    class FakeRun:
        summary = {"kind": search_run.BULK}
        status = "running"

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, _model, _id):
            return FakeRun()

    monkeypatch.setattr(search_run, "TaggingSession", FakeSession)
    events = {schema: threading.Event() for schema in ("t_a", "t_b")}
    for schema, event in events.items():
        monkeypatch.setitem(search_run._cancel, (schema, 1), event)
    with use_schema("t_b"):
        search_run.cancel(1)
    assert events["t_b"].is_set()
    assert not events["t_a"].is_set()
