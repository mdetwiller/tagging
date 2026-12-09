from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import os
import re
import secrets
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from app import main
from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.models import Code, Codebook, Coding, HighlightMark, SearchRun
from app.models_cortico import Highlight
from app.services import judgments, workspaces

PG_URL = os.environ.get("TAGGING_TEST_PG_URL")
needs_pg = pytest.mark.skipif(not PG_URL, reason="needs TAGGING_TEST_PG_URL")

FIXTURES = Path(__file__).parent / "fixtures"
CODE_ALPHABET = set("ABCDEFGHJKMNPQRSTUVWXYZ23456789")


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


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
def test_load_speakers_shows_each_tester_only_their_highlights(ws):
    engine, names, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    codebook = _fixture("reconciled_small.json")
    # Added before the speakers exist: load-speakers must give this tester the view too.
    early, _ = workspaces.add_tester(engine, _label("early"), codebook, None)
    data = {
        "highlights": {
            "9001": {"speaker": "Ana", "speakers": ["Ana", "Ben"]},
            "9002": {"speaker": None, "speakers": []},
            "424242": {"speaker": "Nobody", "speakers": ["Nobody"]},
        }
    }
    assert workspaces.load_speakers(engine, data) == {"loaded": 2, "skipped": 1}
    with engine.connect() as conn:
        rows = conn.execute(
            text(f'SELECT highlight_id, speaker, speakers FROM "{names.cortico}".highlight_speaker ORDER BY 1')
        ).all()
    assert [tuple(r) for r in rows] == [(9001, "Ana", "Ana, Ben"), (9002, None, None)]

    # A re-run updates rather than duplicating.
    data["highlights"]["9001"] = {"speaker": "Ben", "speakers": ["Ben"]}
    workspaces.load_speakers(engine, data)
    later, _ = workspaces.add_tester(engine, _label("later"), codebook, None)
    for tester in (early, later):
        with workspaces.use_schema(tester.schema_name), CorticoSession(bind=app_engine()) as db_c:
            assert judgments.speakers_for(db_c, [9001, 9002, 9004]) == {9001: "Ben"}


@needs_pg
def test_speakers_for_is_empty_before_any_speakers_are_loaded(ws):
    engine, _, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    tester, _ = workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), None)
    with workspaces.use_schema(tester.schema_name), CorticoSession(bind=app_engine()) as db_c:
        assert judgments.speakers_for(db_c, [9001]) == {}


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
    monkeypatch.setenv("SESSION_SECRET", secrets.token_hex(16))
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


def _judge(engine, tester, origin_id: str, highlight_id: int, applied: bool, edge_case: bool = False) -> None:
    with workspaces.use_schema(tester.schema_name):
        with TaggingSession(bind=engine) as db_t, CorticoSession(bind=engine) as db_c:
            code_id = db_t.scalar(select(Code.id).where(Code.origin_id == origin_id))
            judgments.judge(db_t, code_id, [highlight_id], applied, db_c=db_c, edge_case=edge_case)


def _view_rows(engine, names) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(f'SELECT * FROM "{names.admin}".all_judgments ORDER BY highlight_id, code_origin_id, tester_label')
        )
        return [dict(r._mapping) for r in rows]


VIEW_COLUMNS = [
    "tester_label", "highlight_id", "highlight_text", "code_origin_id", "code_name",
    "verdict", "edge_case", "facilitator", "judged_at", "cortico_codes",
]


@needs_pg
def test_combined_view_empty_without_testers(ws):
    engine, names, _, _ = ws
    workspaces.rebuild_combined_view(engine)
    with engine.connect() as conn:
        result = conn.execute(text(f'SELECT * FROM "{names.admin}".all_judgments'))
        assert list(result.keys()) == VIEW_COLUMNS
        assert result.all() == []


@needs_pg
def test_combined_view_matches_by_origin(ws):
    engine, names, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    codebook = _fixture("reconciled_small.json")
    tester_a, _ = workspaces.add_tester(engine, _label("a"), codebook, [{"highlight_id": 9002}])
    tester_b, _ = workspaces.add_tester(engine, _label("b"), codebook, None)
    with workspaces.use_schema(tester_a.schema_name), TaggingSession(bind=engine) as db_t:
        db_t.scalars(select(Code).where(Code.origin_id == "rc-child-a1")).one().name = "Renamed in A"
        db_t.commit()
    _judge(engine, tester_a, "rc-child-a1", 9002, True, edge_case=True)
    _judge(engine, tester_b, "rc-child-a1", 9002, True)

    rows = _view_rows(engine, names)
    assert [(r["tester_label"], r["code_origin_id"], r["code_name"]) for r in rows] == [
        (tester_a.label, "rc-child-a1", "Renamed in A"),
        (tester_b.label, "rc-child-a1", "Digital Disconnection"),
    ]
    assert [(r["edge_case"], r["facilitator"]) for r in rows] == [(True, True), (False, False)]
    assert {r["highlight_text"] for r in rows} == {"Nobody knew the bus schedule changed until the stop was empty."}
    assert all(r["verdict"] == "applied" and r["judged_at"] is not None for r in rows)
    with app_engine().connect() as conn:
        with pytest.raises(ProgrammingError, match="permission denied"):
            conn.execute(text(f'SELECT * FROM "{names.admin}".all_judgments'))


@needs_pg
def test_combined_view_latest_verdict(ws):
    engine, names, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    tester, _ = workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), None)
    _judge(engine, tester, "rc-child-a1", 9001, True, edge_case=True)
    _judge(engine, tester, "rc-child-a1", 9001, False)
    with workspaces.use_schema(tester.schema_name), TaggingSession(bind=engine) as db_t:
        code_id = db_t.scalar(select(Code.id).where(Code.origin_id == "rc-child-a1"))
        db_t.add(
            Coding(
                code_id=code_id, highlight_id=9001, conversation_id=101, is_ai_generated=True,
                ai_probability=0.9, status="suggested", created_by=101,
            )
        )
        db_t.commit()
    rows = _view_rows(engine, names)
    assert [(r["highlight_id"], r["verdict"], r["edge_case"]) for r in rows] == [(9001, "not_applied", False)]


@needs_pg
def test_combined_view_cortico_codes(ws):
    engine, names, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    tester, _ = workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), None)
    _judge(engine, tester, "rc-child-a1", 9004, True)
    rows = _view_rows(engine, names)
    assert [r["cortico_codes"] for r in rows] == ["Family Ties\nFood\nShared Resources"]


@needs_pg
def test_rebuild_views_rebuilds_combined_view(ws):
    engine, names, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    tester, _ = workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), None)
    with engine.begin() as conn:
        conn.execute(text(f'DROP VIEW "{names.admin}".all_judgments'))
    workspaces.rebuild_views(engine)
    _judge(engine, tester, "rc-child-a1", 9001, True)
    assert len(_view_rows(engine, names)) == 1


@needs_pg
def test_export_csv_rows(ws, tmp_path):
    engine, names, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    codebook = _fixture("reconciled_small.json")
    tester_b, _ = workspaces.add_tester(engine, _label("b"), codebook, None)
    tester_a, _ = workspaces.add_tester(engine, _label("a"), codebook, None)
    _judge(engine, tester_b, "rc-child-a1", 9004, False)
    _judge(engine, tester_a, "rc-child-a1", 9004, True)
    _judge(engine, tester_a, "rc-child-a1", 9001, True)
    out = tmp_path / "judgments.csv"
    assert workspaces.export_judgments(engine, out) == 3
    with out.open(encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = list(reader)
    assert header == VIEW_COLUMNS
    assert [(r[1], r[0], r[5]) for r in rows] == [
        ("9001", tester_a.label, "applied"),
        ("9004", tester_a.label, "applied"),
        ("9004", tester_b.label, "not_applied"),
    ]
    assert rows[1][9] == "Family Ties\nFood\nShared Resources"


@needs_pg
def test_export_without_view_rebuilds_it(ws, tmp_path):
    engine, _, _, _ = ws
    out = tmp_path / "judgments.csv"
    assert workspaces.export_judgments(engine, out) == 0
    with out.open(encoding="utf-8", newline="") as f:
        assert list(csv.reader(f)) == [VIEW_COLUMNS]


@needs_pg
def test_export_csv_neutralises_formulas(ws, tmp_path):
    engine, _, _, _ = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    tester, _ = workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), None)
    with workspaces.use_schema(tester.schema_name), TaggingSession(bind=engine) as db_t:
        db_t.scalars(select(Code).where(Code.origin_id == "rc-child-a1")).one().name = '=HYPERLINK("x")'
        db_t.commit()
    _judge(engine, tester, "rc-child-a1", 9001, True)
    out = tmp_path / "judgments.csv"
    assert workspaces.export_judgments(engine, out) == 1
    with out.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))[1:]
    assert rows[0][4] == '\'=HYPERLINK("x")'
    assert rows[0][1] == "9001" and rows[0][5] == "applied"
    for value in ("+1", "-1", "@x", "\tx", "\rx"):
        assert workspaces._csv_cell(value) == "'" + value
    assert workspaces._csv_cell("plain") == "plain" and workspaces._csv_cell(-1) == -1


class _FakeEmbeddings:
    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        return [[1.0, float(len(t) % 7), 0.5] for t in texts], 5 * len(texts)


@pytest.fixture
def hosted_vectors(ws, monkeypatch):
    """Vectors stored in the database, highlights read from the stand-in cortico schema."""
    from app.services import embeddings

    _, names, _, _ = ws
    monkeypatch.setattr(embeddings, "_use_db_storage", lambda: True)
    monkeypatch.setattr(embeddings, "SHARED_SCHEMA", names.cortico)
    embeddings.clear_cache()
    yield
    embeddings.clear_cache()


def _code_blob_ids(engine, schema: str) -> list[int]:
    with engine.connect() as conn:
        return conn.execute(text(f'SELECT ids FROM "{schema}".embedding_blob WHERE kind = \'codes\'')).scalar() or []


@needs_pg
def test_add_tester_embeds_codes_so_find_more_starts(ws, hosted_vectors, monkeypatch):
    import functools

    from app.services import embeddings, search_run

    engine, _, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    workspaces.embed_highlights(engine, _FakeEmbeddings())
    client = _FakeEmbeddings()
    tester, _ = workspaces.add_tester(engine, _label("a"), _fixture("reconciled_small.json"), None, embed_client=client)
    assert client.calls == 1

    as_app = app_engine()
    for module in (search_run, embeddings):
        monkeypatch.setattr(module, "TaggingSession", functools.partial(TaggingSession, bind=as_app))
        monkeypatch.setattr(module, "CorticoSession", functools.partial(CorticoSession, bind=as_app))
    launched: list[int] = []
    monkeypatch.setattr(search_run, "_launch", lambda run_id, bulk=False: launched.append(run_id))
    embeddings.clear_cache()
    with workspaces.use_schema(tester.schema_name):
        with TaggingSession(bind=as_app) as db_t:
            code_id = db_t.scalar(select(Code.id).where(Code.origin_id == "rc-child-a1"))
            assert db_t.scalar(select(func.count()).select_from(Code).where(Code.query_stale)) == 0
        run_id = search_run.start_run(code_id)
    assert launched == [run_id]
    assert code_id in _code_blob_ids(engine, tester.schema_name)


@needs_pg
def test_admin_no_embed_then_embed_codes(ws, monkeypatch, tmp_path, capsys):
    import importlib.util

    from app.services import embeddings

    engine, _, _, _ = ws
    spec = importlib.util.spec_from_file_location("admin_cli", Path(__file__).parent.parent / "scripts" / "admin.py")
    admin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(admin)
    monkeypatch.setattr(admin, "_engine", lambda: engine)
    client = _FakeEmbeddings()
    monkeypatch.setattr(embeddings, "OpenAIEmbeddingClient", lambda: client)
    embeddings.clear_cache()

    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    codebook = tmp_path / "codebook.json"
    codebook.write_text(json.dumps(_fixture("reconciled_small.json")))
    label = _label("a")

    def run(*argv: str) -> int:
        monkeypatch.setattr("sys.argv", ["admin.py", *argv])
        return admin.main()

    assert run("add-tester", "--label", label, "--codebook", str(codebook), "--no-embed") == 0
    out = capsys.readouterr().out
    assert "Access code" in out and "embed-codes" in out
    assert client.calls == 0
    schema = workspaces.schema_for_label(label)
    stale = workspaces.estimate_tester_code_tokens(engine, label)
    assert stale["stale_codes"] > 0 and stale["est_tokens"] > 0
    assert _code_blob_ids(engine, schema) == []

    assert run("embed-codes", "--label", label) == 0
    out = capsys.readouterr().out
    assert f"Embedding {stale['stale_codes']} code queries" in out and "Embedded" in out
    assert client.calls == 1
    assert workspaces.estimate_tester_code_tokens(engine, label)["stale_codes"] == 0
    assert len(_code_blob_ids(engine, schema)) == stale["stale_codes"]
    with workspaces.use_schema(schema), TaggingSession(bind=engine) as db_t:
        assert db_t.scalar(select(func.count()).select_from(Code).where(Code.query_stale)) == 0

    assert run("embed-codes", "--label", label) == 0
    assert "already has a current query embedding" in capsys.readouterr().out
    assert client.calls == 1
    embeddings.clear_cache()


@needs_pg
def test_tester_usage_reads_each_schema_and_the_app_role_can_ping(ws):
    from app.models import ActivityPing
    from app.services import usage

    engine, _, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    codebook = _fixture("reconciled_small.json")
    tester_a, _ = workspaces.add_tester(engine, _label("a"), codebook, None)
    tester_b, _ = workspaces.add_tester(engine, _label("b"), codebook, None)
    _judge(engine, tester_a, "rc-child-a1", 9001, True)
    with workspaces.use_schema(tester_a.schema_name), TaggingSession(bind=app_engine()) as db_t:
        usage.record_ping(db_t, 60)
        usage.record_ping(db_t, 30)
        assert db_t.scalar(select(func.count(ActivityPing.id))) == 2

    report = {t["label"]: t for t in workspaces.tester_usage(engine)}
    a, b = report[tester_a.label], report[tester_b.label]
    assert (a["judged"], a["active_seconds"], len(a["sessions"])) == (1, 90, 1)
    assert a["last_seen_at"] is not None and a["finished_all_at"] is None
    assert (b["judged"], b["active_seconds"], b["sessions"], b["last_seen_at"]) == (0, 0, [], None)
    assert a["codes"] == b["codes"] > 0
