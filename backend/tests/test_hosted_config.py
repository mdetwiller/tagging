from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import get_config
from app.main import app

# Uncached, so the process-wide config that modules already hold is never replaced.
load_config = get_config.__wrapped__


def test_local_mode_by_default(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert load_config().hosted is False
    assert load_config().search.sample_size == 200
    assert get_config().hosted is False
    with TestClient(app) as client:
        assert client.get("/health").json() == {"ok": True, "hosted": False}


def test_hosted_sample_size(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:1/x")
    config = load_config()
    assert config.hosted is True
    assert config.search.sample_size == 100
    assert config.hosted_settings.allowed_origins == ["http://localhost:5176", "https://tagging-alpha.vercel.app"]


def test_test_pg_url_never_makes_the_app_hosted(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("TAGGING_TEST_PG_URL", "postgresql+psycopg://u:p@localhost:1/x")
    config = load_config()
    assert config.hosted is False
    assert config.search.sample_size == 200
