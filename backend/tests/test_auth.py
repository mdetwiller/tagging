from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.config import get_config
from app.db import CorticoSession, TaggingSession, get_cortico_db, get_tagging_db
from app.main import app
from app.routers import session as session_router
from app.services import workspaces
from app.tenant import current_schema

PG_URL = os.environ.get("TAGGING_TEST_PG_URL")
needs_pg = pytest.mark.skipif(not PG_URL, reason="needs TAGGING_TEST_PG_URL")

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
ENTER_CODE = {"detail": "Enter your access code"}


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def secret(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", secrets.token_hex(16))


@pytest.fixture
def hosted_mode(monkeypatch, secret):
    """Hosted behaviour on for this test only: `Config.hosted` reads `database_url`, and every
    hosted check reads the cached config at call time."""
    monkeypatch.setattr(get_config(), "database_url", PG_URL or "postgresql+psycopg://hosted.invalid/x")
    session_router.clear_failures()
    yield
    session_router.clear_failures()


# Tokens.


def test_token_roundtrip(secret):
    token = auth.make_token(42, NOW)
    assert auth.read_token(token, NOW + timedelta(hours=1)) == 42


def test_token_expired(secret):
    token = auth.make_token(42, NOW)
    ttl = timedelta(hours=get_config().hosted_settings.token_ttl_hours)
    assert auth.read_token(token, NOW + ttl - timedelta(seconds=1)) == 42
    assert auth.read_token(token, NOW + ttl) is None


def test_token_tampered(secret, monkeypatch):
    token = auth.make_token(42, NOW)
    tester_id, expiry, signature = token.split(".")
    assert auth.read_token(f"43.{expiry}.{signature}", NOW) is None
    assert auth.read_token(f"{tester_id}.{int(expiry) + 1}.{signature}", NOW) is None
    assert auth.read_token(f"{tester_id}.{expiry}.{'0' * len(signature)}", NOW) is None
    for junk in ("", "abc", "1.2", "x.y.z", "1.2.3.4", f"\u00b2.{expiry}.{signature}"):
        assert auth.read_token(junk, NOW) is None
    monkeypatch.setenv("SESSION_SECRET", secrets.token_hex(16))
    assert auth.read_token(token, NOW) is None


def test_token_needs_secret(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        auth.make_token(1, NOW)


def test_hosted_startup_refuses_without_secret(monkeypatch):
    from app import main

    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.setattr(get_config(), "database_url", "postgresql+psycopg://hosted.invalid/x")
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        with TestClient(main.app):
            pass


def test_hosted_startup_refuses_short_secret(monkeypatch):
    from app import main

    short = "s" * (auth.MIN_SECRET_LENGTH - 1)
    monkeypatch.setenv("SESSION_SECRET", short)
    monkeypatch.setattr(get_config(), "database_url", "postgresql+psycopg://hosted.invalid/x")
    with pytest.raises(RuntimeError, match="at least 32 characters") as caught:
        with TestClient(main.app):
            pass
    assert short not in str(caught.value)
    monkeypatch.setenv("SESSION_SECRET", "s" * auth.MIN_SECRET_LENGTH)
    assert auth.session_secret() == b"s" * auth.MIN_SECRET_LENGTH


def test_export_filename_header_exposed():
    response = TestClient(app).get("/health", headers={"Origin": "http://localhost:5176"})
    assert "content-disposition" in response.headers["access-control-expose-headers"].lower()


def test_hosted_session_fails_closed(monkeypatch):
    """A hosted session that opens with no tester schema raises instead of using `public`."""
    monkeypatch.setattr(get_config(), "database_url", "postgresql+psycopg://hosted.invalid/x")
    for session_cls in (TaggingSession, CorticoSession):
        with session_cls() as db:
            with pytest.raises(RuntimeError, match="no tester schema"):
                db.connection()


def test_local_mode_needs_no_token():
    client = TestClient(app)
    response = client.get("/codebook_versions")
    assert response.status_code != 401 and response.json() != {"detail": "Enter your access code"}
    assert client.post("/session", json={"code": "ANYTHING"}).status_code == 404


def test_middleware_context_reaches_sync_endpoint(hosted_mode, monkeypatch):
    """The schema the middleware sets is what a sync endpoint (run in the threadpool) sees."""
    inner = FastAPI()

    @inner.get("/where")
    def where() -> dict:
        return {"schema": current_schema.get()}

    tester = workspaces.Tester(id=7, label="Seven", schema_name="t_seven")
    monkeypatch.setattr(auth, "load_tester", lambda tester_id: tester if tester_id == 7 else None)
    client = TestClient(auth.TenantMiddleware(inner))
    assert client.get("/where").status_code == 401
    headers = {"Authorization": f"Bearer {auth.make_token(7, datetime.now(timezone.utc))}"}
    assert client.get("/where", headers=headers).json() == {"schema": "t_seven"}


def test_hosted_only_routes_forbidden(hosted_mode, monkeypatch):
    tester = workspaces.Tester(id=7, label="Seven", schema_name="t_seven")
    monkeypatch.setattr(auth, "load_tester", lambda tester_id: tester)
    headers = {"Authorization": f"Bearer {auth.make_token(7, datetime.now(timezone.utc))}"}
    client = TestClient(app)
    forbidden = {"detail": "Only the researcher can do this, with the admin script"}
    response = client.post("/codebooks/import", headers=headers, files={"file": ("c.json", b"{}")})
    assert (response.status_code, response.json()) == (403, forbidden)
    response = client.post("/embeddings", headers=headers, json={"confirm": True})
    assert (response.status_code, response.json()) == (403, forbidden)


# Routes against Postgres.


@pytest.fixture
def testers(ws, hosted_mode):
    """Two testers with their own workspaces; the app's sessions use a one-connection pool, so
    both testers' requests share a pooled connection."""
    engine, _, _, app_engine = ws
    workspaces.load_cortico(engine, _fixture("highlights_small.json"))
    codebook = _fixture("reconciled_small.json")
    a, code_a = workspaces.add_tester(engine, f"a {secrets.token_hex(3)}", codebook, None)
    b, code_b = workspaces.add_tester(engine, f"b {secrets.token_hex(3)}", codebook, None)
    pooled = app_engine(pool_size=1, max_overflow=0)

    def tagging_db():
        with TaggingSession(bind=pooled) as db:
            yield db

    def cortico_db():
        with CorticoSession(bind=pooled) as db:
            yield db

    app.dependency_overrides[get_tagging_db] = tagging_db
    app.dependency_overrides[get_cortico_db] = cortico_db
    try:
        yield engine, (a, code_a), (b, code_b)
    finally:
        app.dependency_overrides.clear()


def _login(client: TestClient, code: str) -> dict:
    response = client.post("/session", json={"code": code})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


@needs_pg
def test_no_token_401(testers):
    client = TestClient(app)
    response = client.get("/codebooks/current")
    assert (response.status_code, response.json()) == (401, ENTER_CODE)
    response = client.get("/codebooks/current", headers={"Authorization": "Bearer nonsense"})
    assert (response.status_code, response.json()) == (401, ENTER_CODE)
    assert client.get("/health").status_code == 200
    assert client.options("/codebooks/current", headers={"Origin": "http://localhost:5176", "Access-Control-Request-Method": "GET"}).status_code == 200
    assert client.get("/session/me").status_code == 401


@needs_pg
def test_login_then_codes_scoped(testers):
    engine, (a, code_a), (b, _) = testers
    client = TestClient(app)
    response = client.post("/session", json={"code": code_a})
    assert response.json()["tester"] == {"id": a.id, "label": a.label}
    headers = {"Authorization": f"Bearer {response.json()['token']}"}
    assert client.get("/session/me", headers=headers).json() == {"id": a.id, "label": a.label}

    with workspaces.use_schema(b.schema_name), TaggingSession(bind=engine) as db:
        from app.models import Code

        db.query(Code).filter(Code.parent_code_id.is_(None)).first().name = "Only in B"
        db.commit()
    names = [c["name"] for c in client.get("/codebooks/current", headers=headers).json()["codes"]]
    assert names and "Only in B" not in names


@needs_pg
def test_disabled_tester_401(testers):
    engine, (a, code_a), _ = testers
    client = TestClient(app)
    headers = _login(client, code_a)
    workspaces.disable_tester(engine, a.label)
    response = client.get("/codebooks/current", headers=headers)
    assert (response.status_code, response.json()) == (401, ENTER_CODE)
    assert client.post("/session", json={"code": code_a}).status_code == 401


@needs_pg
def test_code_normalized_login(testers):
    _, (a, code_a), _ = testers
    client = TestClient(app)
    spaced = f" {code_a[:4].lower()}-{code_a[4:8]} {code_a[8:].lower()} "
    response = client.post("/session", json={"code": spaced})
    assert response.status_code == 200
    assert response.json()["tester"]["id"] == a.id


@needs_pg
def test_login_rate_limited_429(testers, monkeypatch):
    _, (_, code_a), _ = testers
    monkeypatch.setattr(get_config().hosted_settings, "login_max_failures", 3)
    client = TestClient(app)
    for _ in range(3):
        assert client.post("/session", json={"code": "WRONGWRONGXX"}).status_code == 401
    assert client.post("/session", json={"code": "WRONGWRONGXX"}).status_code == 429
    assert client.post("/session", json={"code": code_a}).status_code == 429


@needs_pg
def test_import_forbidden_hosted(testers):
    _, (_, code_a), _ = testers
    client = TestClient(app)
    headers = _login(client, code_a)
    response = client.post("/codebooks/import", headers=headers, files={"file": ("c.json", json.dumps(_fixture("reconciled_small.json")).encode())})
    assert response.status_code == 403
    assert response.json() == {"detail": "Only the researcher can do this, with the admin script"}


@needs_pg
def test_two_testers_interleaved(testers):
    engine, (a, code_a), (b, code_b) = testers
    from app.models import Codebook

    with workspaces.use_schema(b.schema_name), TaggingSession(bind=engine) as db:
        db.add(Codebook(name="Extra in B"))
        db.commit()
    client = TestClient(app)
    headers = {a.id: _login(client, code_a), b.id: _login(client, code_b)}
    expected = {}
    for tester in (a, b):
        expected[tester.id] = client.get("/codebooks/current", headers=headers[tester.id]).json()["id"]
    assert expected[a.id] != expected[b.id]
    for i in range(20):
        tester = (a, b)[i % 2]
        assert client.get("/codebooks/current", headers=headers[tester.id]).json()["id"] == expected[tester.id]

