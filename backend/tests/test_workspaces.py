from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, ProgrammingError

from app import main
from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.models import Code, Codebook, HighlightMark, SearchRun
from app.models_admin import SharedNames
from app.models_cortico import Highlight
from app.services import workspaces

PG_URL = os.environ.get("TAGGING_TEST_PG_URL")
needs_pg = pytest.mark.skipif(not PG_URL, reason="needs TAGGING_TEST_PG_URL")

FIXTURES = Path(__file__).parent / "fixtures"
CODE_ALPHABET = set("ABCDEFGHJKMNPQRSTUVWXYZ23456789")


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def ws(monkeypatch):
    """Stand-ins for the admin and cortico schemas and a uniquely named app role, so nothing
    collides with a real setup. Everything the test made is dropped afterwards."""
    suffix = secrets.token_hex(4)
    role, password = f"tagging_app_{suffix}", secrets.token_hex(12)
    names = SharedNames(admin=f"adm_{suffix}", cortico=f"cor_{suffix}", app_role=role)
    monkeypatch.setattr(workspaces, "DEFAULT_NAMES", names)
    engine = create_engine(PG_URL)
    app_engines: list = []

    def app_engine():
        url = make_url(PG_URL).set(username=role, password=password)
        engine_ = create_engine(url)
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


def _label(name: str) -> str:
    return f"{name} {secrets.token_hex(3)}"


def _count(engine, sql: str) -> int:
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar()


def test_normalize_code():
    assert workspaces.normalize_code(" abcd-efgh 2345 ") == "ABCDEFGH2345"


def test_scram_verifier_format():
    verifier = workspaces.scram_verifier("pw", salt=b"0123456789abcdef")
    assert re.fullmatch(r"SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]{24}\$[A-Za-z0-9+/=]{44}:[A-Za-z0-9+/=]{44}", verifier)
    assert workspaces.scram_verifier("pw", salt=b"0123456789abcdef") == verifier
    with pytest.raises(ValueError):
        workspaces.scram_verifier("pässword")


def test_slug_rejects_unusable_labels():
    assert workspaces.schema_for_label("Tester A (pilot)") == "t_tester_a_pilot"
    with pytest.raises(ValueError):
        workspaces.schema_for_label("---")


@needs_pg
def test_app_role_logs_in_with_password_sent_as_verifier(ws):
    engine, _, role, app_engine = ws
    with app_engine().connect() as conn:
        assert conn.execute(text("SELECT current_user")).scalar() == role
    with engine.connect() as conn:
        stored = conn.execute(text("SELECT rolpassword FROM pg_authid WHERE rolname = :r"), {"r": role}).scalar()
    assert stored.startswith("SCRAM-SHA-256$4096:")


@needs_pg
def test_role_failure_hides_password(ws):
    engine, _, _, app_engine = ws
    other, password = f"tagging_other_{secrets.token_hex(4)}", f"pw-{secrets.token_hex(12)}"
    try:
        # The app role lacks CREATEROLE, so the role statement itself fails.
        with pytest.raises(workspaces.RoleSetupError) as caught:
            workspaces.setup_database(app_engine(), other, password)
        message = str(caught.value)
        assert "permission denied" in message
        assert password not in message and "PASSWORD" not in message and "SCRAM" not in message
        assert caught.value.__cause__ is None and caught.value.__suppress_context__
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP ROLE IF EXISTS "{other}"'))


@needs_pg
def test_load_cortico_counts_and_skips_removed(ws):
    engine, names, _, _ = ws
    counts = workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    assert counts == {"highlights": 4, "conversations": 2, "codes": 9}
    ids = _count(engine, f'SELECT array_agg(id ORDER BY id) FROM "{names.cortico}".highlight')
    assert ids == [9001, 9002, 9004, 9005]
    assert _count(engine, f'SELECT count(*) FROM "{names.cortico}".project') == 1
    with engine.connect() as conn:
        columns = set(
            conn.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_schema = :s"),
                {"s": names.cortico},
            ).scalars()
        )
    assert not columns & {"user_name", "user_id", "secret", "highlight_share_id", "listen_count"}


@needs_pg
def test_load_cortico_idempotent(ws):
    engine, names, _, _ = ws
    data = _fixture("highlights_small.json")
    workspaces.load_cortico(engine, data)
    assert workspaces.load_cortico(engine, data) == {"highlights": 0, "conversations": 0, "codes": 0}
    assert _count(engine, f'SELECT count(*) FROM "{names.cortico}".highlight') == 4
    assert _count(engine, f'SELECT count(*) FROM "{names.cortico}".cortico_code') == 9


@needs_pg
def test_add_tester_isolated(ws):
    engine, _, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    codebook = _fixture("reconciled_small.json")
    tester_a, code_a = workspaces.add_tester(engine, _label("a"), codebook, [{"highlight_id": 9002}])
    tester_b, code_b = workspaces.add_tester(engine, _label("b"), codebook, None)

    assert len(code_a) == 12 and set(code_a) <= CODE_ALPHABET and code_a != code_b
    assert tester_a.code_hash == hashlib.sha256(code_a.encode()).hexdigest()
    assert workspaces.find_tester(engine, code_a.lower()).id == tester_a.id
    with pytest.raises(ValueError, match="already uses"):
        workspaces.add_tester(engine, tester_a.label.upper(), codebook, None)

    counts = {}
    for tester in (tester_a, tester_b):
        with workspaces.use_schema(tester.schema_name):
            with TaggingSession(bind=engine) as db_t:
                counts[tester.schema_name] = db_t.scalar(select(func.count()).select_from(Code))
            with CorticoSession(bind=engine) as db_c:
                assert db_c.scalar(select(func.count()).select_from(Highlight)) == 4
    assert counts[tester_a.schema_name] == counts[tester_b.schema_name] > 0

    with workspaces.use_schema(tester_a.schema_name), TaggingSession(bind=engine) as db_t:
        code = db_t.scalars(select(Code).order_by(Code.id)).first()
        code.name = "Renamed in A"
        db_t.commit()
        marks = db_t.scalars(select(HighlightMark)).all()
        assert [(m.kind, m.highlight_id, m.code_id, m.active) for m in marks] == [("facilitator", 9002, None, True)]
    with workspaces.use_schema(tester_b.schema_name), TaggingSession(bind=engine) as db_t:
        assert db_t.scalar(select(func.count()).select_from(Code).where(Code.name == "Renamed in A")) == 0
        assert db_t.scalar(select(func.count()).select_from(HighlightMark)) == 0


@needs_pg
def test_app_role_writes_its_tables(ws):
    engine, _, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    tester, _ = workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), None)
    as_app = app_engine()
    with workspaces.use_schema(tester.schema_name):
        with TaggingSession(bind=as_app) as db_t:
            db_t.add(Codebook(name="Written by the app role"))
            db_t.commit()
            assert db_t.scalar(select(func.count()).select_from(Codebook)) == 2
        with CorticoSession(bind=as_app) as db_c:
            assert db_c.scalar(select(func.count()).select_from(Highlight)) == 4


@needs_pg
def test_view_refuses_writes(ws):
    engine, _, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    tester, _ = workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), None)
    as_app = app_engine()
    with as_app.connect() as conn:
        # Postgres reports the join view as not updatable before it checks privileges.
        with pytest.raises(DBAPIError, match="highlight"):
            conn.execute(
                text(
                    f'INSERT INTO "{tester.schema_name}".highlight '
                    "(id, conversation_id, text, start_offset, end_offset, review_status) "
                    "VALUES (1, 101, 'x', 0, 1, 'ok')"
                )
            )
    with as_app.connect() as conn:
        # A single-table view is auto-updatable, so only the missing privilege stops this.
        with pytest.raises(ProgrammingError, match="permission denied"):
            conn.execute(
                text(f'UPDATE "{tester.schema_name}".conversation SET title = \'changed\'')
            )
    with as_app.connect() as conn:
        with pytest.raises(ProgrammingError, match="permission denied"):
            conn.execute(text(f'INSERT INTO "{tester.schema_name}".project (id, name) VALUES (1, \'x\')'))


@needs_pg
def test_codes_hidden_from_tester(ws):
    engine, names, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    with app_engine().connect() as conn:
        assert conn.execute(text(f'SELECT count(*) FROM "{names.cortico}".highlight')).scalar() == 4
        with pytest.raises(ProgrammingError, match="permission denied"):
            conn.execute(text(f'SELECT * FROM "{names.cortico}".cortico_code'))


@needs_pg
def test_disable_new_code_and_migrate(ws):
    engine, _, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    label = _label("a")
    tester, old_code = workspaces.add_tester(engine, label, _fixture("reconciled_small.json"), None)
    new = workspaces.new_code(engine, label)
    assert new != old_code
    assert workspaces.find_tester(engine, old_code) is None
    assert workspaces.find_tester(engine, new).id == tester.id
    workspaces.migrate(engine)
    workspaces.rebuild_views(engine)
    workspaces.disable_tester(engine, label)
    assert workspaces.find_tester(engine, new) is None
    assert workspaces.active_tester_schemas(engine) == []


@needs_pg
def test_add_tester_rejects_unknown_marks(ws):
    engine, names, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    with pytest.raises(ValueError, match="9003"):
        workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), [{"highlight_id": 9003}])
    assert _count(engine, f'SELECT count(*) FROM "{names.admin}".tester') == 0


@needs_pg
def test_embed_highlights_writes_blob(ws):
    engine, names, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))

    class FakeClient:
        def embed(self, texts):
            return [[float(len(t)), 1.0, 0.0] for t in texts], 7 * len(texts)

    assert workspaces.estimate_highlight_tokens(engine)["highlights"] == 4
    assert workspaces.embed_highlights(engine, FakeClient()) == 28
    with engine.connect() as conn:
        row = conn.execute(text(f'SELECT ids, vectors, dim FROM "{names.cortico}".embedding_blob WHERE kind = \'highlights\'')).one()
    assert row.ids == [9001, 9002, 9004, 9005] and row.dim == 3
    vectors = np.frombuffer(row.vectors, dtype=np.float32).reshape(4, 3)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)


@needs_pg
def test_startup_fails_orphans_per_tester(ws, monkeypatch):
    engine, _, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    codebook = _fixture("reconciled_small.json")
    testers = [workspaces.add_tester(engine, _label(name), codebook, None)[0] for name in ("a", "b", "off")]
    for tester in testers:
        with workspaces.use_schema(tester.schema_name), TaggingSession(bind=engine) as db_t:
            db_t.add(SearchRun(status="running", summary={"kind": "sample"}))
            db_t.commit()
    workspaces.disable_tester(engine, testers[2].label)

    hosted = get_config().model_copy(update={"database_url": "postgresql+psycopg://hosted.invalid/x"})
    monkeypatch.setattr(main, "get_config", lambda: hosted)
    monkeypatch.setattr(main, "create_tagging_tables", lambda: pytest.fail("hosted startup ran create_all"))

    async def start():
        async with main.lifespan(main.app):
            pass

    asyncio.run(start())
    statuses = []
    for tester in testers:
        with workspaces.use_schema(tester.schema_name), TaggingSession(bind=engine) as db_t:
            statuses.append(db_t.scalar(select(SearchRun.status)))
    assert statuses == ["failed", "failed", "running"]
