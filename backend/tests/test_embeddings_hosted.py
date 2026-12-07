from __future__ import annotations

import functools
import os
import secrets

import numpy as np
import pytest
from sqlalchemy import create_engine, text

from app.db import Base, CorticoSession
from app.models import EmbeddingBlob
from app.models_cortico import Highlight
from app.services import embeddings
from app.tenant import use_schema

PG_URL = os.environ.get("TAGGING_TEST_PG_URL")
needs_pg = pytest.mark.skipif(not PG_URL, reason="needs TAGGING_TEST_PG_URL")


@pytest.fixture
def hosted(monkeypatch):
    """Two tester schemas with the tagging tables, a stand-in for the shared `cortico` schema
    holding only embedding_blob, and embeddings stored in the database. Dropped afterwards."""
    suffix = secrets.token_hex(4)
    a, b, shared = f"t_a_{suffix}", f"t_b_{suffix}", f"c_test_{suffix}"
    engine = create_engine(PG_URL)
    monkeypatch.setattr(embeddings, "_use_db_storage", lambda: True)
    monkeypatch.setattr(embeddings, "SHARED_SCHEMA", shared)
    monkeypatch.setattr(embeddings, "CorticoSession", functools.partial(CorticoSession, bind=engine))
    embeddings.clear_cache()
    with engine.begin() as conn:
        for name in (a, b, shared):
            conn.execute(text(f'CREATE SCHEMA "{name}"'))
    try:
        for name in (a, b):
            Base.metadata.create_all(engine.execution_options(schema_translate_map={None: name}))
        EmbeddingBlob.__table__.create(engine.execution_options(schema_translate_map={None: shared}))
        yield engine, a, b, shared
    finally:
        embeddings.clear_cache()
        engine.dispose()
        cleanup = create_engine(PG_URL)
        with cleanup.begin() as conn:
            for name in (a, b, shared):
                conn.execute(text(f'DROP SCHEMA "{name}" CASCADE'))
        cleanup.dispose()


@needs_pg
def test_code_vectors_roundtrip_per_tester(hosted):
    _, a, b, _ = hosted
    vectors = np.array([[1.0, 0.0, 0.0], [0.0, 0.6, 0.8]], dtype=np.float32)
    with use_schema(a):
        embeddings._save(embeddings.CODES, [7, 9], vectors)
    embeddings.clear_cache()
    with use_schema(a):
        ids, loaded = embeddings._load(embeddings.CODES)
    assert ids == [7, 9]
    assert np.array_equal(loaded, vectors)
    with use_schema(b):
        ids, loaded = embeddings._load(embeddings.CODES)
    assert ids == [] and loaded.size == 0


@needs_pg
def test_rank_limited_to_view(hosted):
    engine, a, _, shared = hosted
    highlight_vectors = np.array([[1.0, 0.0], [0.8, 0.6], [0.99, 0.1]], dtype=np.float32)
    with engine.begin() as conn:
        conn.execute(
            text(
                f'INSERT INTO "{shared}".embedding_blob (kind, ids, vectors, dim, updated_at) '
                "VALUES ('highlights', CAST(:ids AS json), :vectors, 2, now())"
            ),
            {"ids": "[1, 2, 3]", "vectors": highlight_vectors.tobytes()},
        )
    Highlight.__table__.create(engine.execution_options(schema_translate_map={None: a}))
    with engine.begin() as conn:
        for hid in (1, 2):
            conn.execute(
                text(
                    f'INSERT INTO "{a}".highlight '
                    "(id, conversation_id, text, start_offset, end_offset, review_status) "
                    "VALUES (:id, 1, 'x', 0, 1, 'ok')"
                ),
                {"id": hid},
            )
    with use_schema(a):
        embeddings._save(embeddings.CODES, [5], np.array([[1.0, 0.0]], dtype=np.float32))
        ranked = embeddings.rank_candidates(5)
    assert ranked == [1, 2]


@needs_pg
def test_highlight_vectors_never_written_in_db_mode(hosted):
    _, a, _, _ = hosted
    with use_schema(a), pytest.raises(RuntimeError):
        embeddings._save(embeddings.HIGHLIGHTS, [1], np.ones((1, 2), dtype=np.float32))
