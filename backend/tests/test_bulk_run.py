from __future__ import annotations

import random
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_config
from app.db import TaggingSession
from app.main import app
from app.models import Coding, SearchRun
from app.schemas import CodeEdit
from app.services import judgments, search_run
from app.services.codebook_edit import edit_code
from tests.test_search_run import FakeJev, codes, concurrency, highlight_ids, sessions  # noqa: F401

BATCH = 25
CORPUS = 60


@pytest.fixture(autouse=True)
def corpus(highlight_ids, monkeypatch):  # noqa: F811
    """Bulk runs here see only the first CORPUS snapshot highlights, because a full-corpus run
    commits one row per highlight (about 4,800) and would make each test take seconds."""
    keep = highlight_ids[:CORPUS]
    kept = set(keep)
    init = search_run._Judging.__init__

    def small(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self.highlights = {h: v for h, v in self.highlights.items() if h in kept}
        self.all_ids = [h for h in self.all_ids if h in kept]

    monkeypatch.setattr(search_run._Judging, "__init__", small)
    return keep


@pytest.fixture
def unlocked(monkeypatch):
    """Every code is unlocked: a clean streak of zero verdicts is enough."""
    monkeypatch.setattr(get_config().bulk, "clean_streak", 0)


@pytest.fixture
def batch(concurrency):  # noqa: F811
    concurrency(BATCH)


@pytest.fixture
def facilitator():
    """Marks highlights as facilitator turns, and un-marks them after the test."""
    marked: list[int] = []

    def mark(ids: list[int]) -> None:
        with TaggingSession() as s:
            judgments.set_facilitator(s, ids, True)
        marked.extend(ids)

    yield mark
    if marked:
        with TaggingSession() as s:
            judgments.set_facilitator(s, marked, False)


def _judge(code_id: int, ids: list[int], applied: bool = True) -> None:
    with TaggingSession() as s:
        judgments.judge(s, code_id, ids, applied)


def _asked(client: FakeJev) -> list[int]:
    return [b["state"]["highlight"]["id"] for b in client.bodies]


def _bulk(sessions, code_id: int, client) -> SearchRun:  # noqa: F811
    db_c, db_t = sessions
    run_id = search_run.create_run(db_t, code_id, bulk=True)
    search_run.run_search(db_c, db_t, run_id, client, random.Random(0))
    db_t.expire_all()
    return db_t.get(SearchRun, run_id)


def _cancelled_bulk(sessions, code_id: int, score=lambda h, c: 0.0) -> tuple[SearchRun, FakeJev]:  # noqa: F811
    """A bulk run cancelled during its first batch."""
    db_c, db_t = sessions
    run_id = search_run.create_run(db_t, code_id, bulk=True)

    def on_call(n: int) -> None:
        if n == 1:
            search_run.cancel(run_id)

    client = FakeJev(score, on_call=on_call)
    search_run.run_search(db_c, db_t, run_id, client, random.Random(0))
    db_t.expire_all()
    return db_t.get(SearchRun, run_id), client


def _resume(monkeypatch, run_id: int, score=lambda h, c: 0.0) -> FakeJev:
    client = FakeJev(score)
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)
    search_run.resume_bulk(run_id)
    search_run.join(run_id, timeout=60)
    return client


def _status(run_id: int) -> SearchRun:
    with TaggingSession() as s:
        run = s.get(SearchRun, run_id)
        s.expunge(run)
        return run


def test_bulk_asks_one_code_per_request(codes, sessions, batch):  # noqa: F811
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.0)
    run = _bulk(sessions, a, client)
    assert run.status == "done"
    assert client.bodies
    assert all(set(b["questions"]) == {f"c{a}"} for b in client.bodies)


def test_bulk_skips_facilitator_and_human_judged(codes, sessions, corpus, batch, facilitator):  # noqa: F811
    a, b = codes["A"], codes["B"]
    facilitator(corpus[:3])
    _judge(a, corpus[3:6])
    _judge(b, corpus[6:9])  # a verdict for another code does not skip the highlight
    client = FakeJev(lambda h, c: 0.0)
    run = _bulk(sessions, a, client)
    expected = set(corpus) - set(corpus[:6])
    assert sorted(_asked(client)) == sorted(expected)
    assert run.summary["total"] == len(expected)
    assert run.summary["answered"] == len(expected)
    assert run.summary["kind"] == "bulk"
    assert run.summary["code_id"] == a
    assert run.scope_code_id is None


def test_bulk_writes_suggested_ai_rows(codes, sessions, batch):  # noqa: F811
    a = codes["A"]
    run = _bulk(sessions, a, FakeJev(lambda h, c: 0.9 if h % 2 else 0.1))
    _, db_t = sessions
    rows = list(db_t.scalars(select(Coding).where(Coding.run_id == run.id)))
    assert len(rows) == run.summary["answered"]
    assert all(r.status == "suggested" and r.is_ai_generated and r.code_id == a for r in rows)
    assert all(r.ai_metadata["run_id"] == run.id and r.ai_metadata["question_instructions_hash"] for r in rows)
    assert run.summary["positives"] == sum(1 for r in rows if r.ai_probability >= 0.5)


def test_bulk_asks_highlights_with_proposal_ai_rows(codes, sessions, corpus, batch):  # noqa: F811
    """An AI row with no run_id (from an accepted drift proposal) is not this run's answer."""
    a = codes["A"]
    _, db_t = sessions
    db_t.add(
        Coding(
            code_id=a, highlight_id=corpus[0], conversation_id=1, is_ai_generated=True,
            ai_probability=0.9, status="suggested", created_by=101, run_id=None,
        )
    )
    db_t.commit()
    client = FakeJev(lambda h, c: 0.0)
    _bulk(sessions, a, client)
    assert corpus[0] in _asked(client)


def test_bulk_is_not_a_current_sample(codes, sessions, batch):  # noqa: F811
    a = codes["A"]
    _bulk(sessions, a, FakeJev(lambda h, c: 0.9))
    _, db_t = sessions
    assert a not in judgments.current_samples(db_t)


def test_start_bulk_locked_returns_409(codes):  # noqa: F811
    with pytest.raises(search_run.RunConflict, match="not unlocked"):
        search_run.start_bulk(codes["A"])


def test_start_bulk_retired_or_unknown_code(codes, unlocked):  # noqa: F811
    with TaggingSession() as s:
        edit_code(s, codes["B"], CodeEdit(status="RETIRED"))
    with pytest.raises(search_run.RunConflict, match="not an active code"):
        search_run.start_bulk(codes["B"])
    with pytest.raises(search_run.ScopeCodeNotFound):
        search_run.start_bulk(10**9)


def test_start_bulk_while_run_running_returns_409(codes, unlocked):  # noqa: F811
    with TaggingSession() as s:
        other = search_run.create_run(s, None)
    try:
        with pytest.raises(search_run.RunConflict, match="already running"):
            search_run.start_bulk(codes["A"])
    finally:
        with TaggingSession() as s:
            s.get(SearchRun, other).status = "failed"
            s.commit()


def test_start_bulk_refused_while_current_bulk_run_exists(codes, sessions, batch, unlocked):  # noqa: F811
    a = codes["A"]
    run, _ = _cancelled_bulk(sessions, a)
    assert run.status == "cancelled"
    with pytest.raises(search_run.RunConflict, match="current bulk run"):
        search_run.start_bulk(a)


def test_cancel_stops_between_batches(codes, sessions, batch):  # noqa: F811
    run, client = _cancelled_bulk(sessions, codes["A"])
    assert run.status == "cancelled"
    assert run.finished_at is not None
    assert len(client.bodies) == BATCH
    assert run.summary["answered"] == BATCH < run.summary["total"]
    assert ("local", run.id) not in search_run._cancel


def test_cancel_unknown_or_not_running(codes, sessions, batch):  # noqa: F811
    with pytest.raises(search_run.RunNotFound):
        search_run.cancel(10**9)
    run = _bulk(sessions, codes["A"], FakeJev(lambda h, c: 0.0))
    with pytest.raises(search_run.RunConflict, match="not running"):
        search_run.cancel(run.id)


def test_resume_asks_only_unanswered(codes, sessions, corpus, batch, monkeypatch):  # noqa: F811
    a = codes["A"]
    run, first = _cancelled_bulk(sessions, a, score=lambda h, c: 0.9)
    second = _resume(monkeypatch, run.id, score=lambda h, c: 0.9)
    asked_first, asked_second = _asked(first), _asked(second)
    assert len(asked_first + asked_second) == len(set(asked_first + asked_second)) == len(corpus)
    done = _status(run.id)
    assert done.status == "done" and done.finished_at is not None
    assert done.summary["answered"] == done.summary["total"] == len(corpus)
    assert done.summary["positives"] == len(corpus)
    assert done.requests == len(corpus)
    assert "error" not in done.summary
    assert ("local", run.id) not in search_run._cancel


def test_resume_skips_highlights_judged_since_cancel(codes, sessions, corpus, batch, monkeypatch):  # noqa: F811
    a = codes["A"]
    run, first = _cancelled_bulk(sessions, a)
    judged = [h for h in corpus if h not in set(_asked(first))][:4]
    _judge(a, judged, applied=False)
    second = _resume(monkeypatch, run.id)
    assert not set(judged) & set(_asked(second))
    done = _status(run.id)
    assert done.status == "done"
    assert done.summary["total"] == len(corpus) - len(judged)


def test_resume_after_orphaned_restart(codes, sessions, corpus, batch, monkeypatch):  # noqa: F811
    a = codes["A"]
    run, first = _cancelled_bulk(sessions, a)
    with TaggingSession() as s:
        s.get(SearchRun, run.id).status = "running"  # as if the server stopped mid-run
        s.commit()
        search_run.fail_orphaned_runs(s)
    assert _status(run.id).status == "failed"
    second = _resume(monkeypatch, run.id)
    assert set(_asked(first)).isdisjoint(_asked(second))
    done = _status(run.id)
    assert done.status == "done"
    assert "error" not in done.summary
    assert done.summary["answered"] == len(corpus)


def test_resume_done_run_with_gaps_asks_only_those(codes, sessions, corpus, batch, monkeypatch):  # noqa: F811
    a = codes["A"]
    missing = corpus[10]
    first = FakeJev(lambda h, c: None if h == missing else 0.0, fail_calls={3, 30})
    run = _bulk(sessions, a, first)
    failed = {first.bodies[n - 1]["state"]["highlight"]["id"] for n in (3, 30)}
    assert run.status == "done"
    assert run.summary["answered"] == len(corpus) - 3 < run.summary["total"] == len(corpus)
    first_finish = run.summary["first_finished_at"]
    assert first_finish == run.finished_at.isoformat()
    second = _resume(monkeypatch, run.id)
    assert set(_asked(second)) == failed | {missing}
    done = _status(run.id)
    assert done.status == "done"
    assert done.summary["answered"] == done.summary["total"] == len(corpus)
    # A resume moves finished_at but never the first finish (the corrections baseline).
    assert done.summary["first_finished_at"] == first_finish
    assert done.finished_at.isoformat() != first_finish


def test_find_more_allowed_while_bulk_done_with_gaps(codes, sessions, corpus, batch):  # noqa: F811
    a = codes["A"]
    run = _bulk(sessions, a, FakeJev(lambda h, c: None if h == corpus[0] else 0.0))
    assert run.status == "done" and run.summary["answered"] < run.summary["total"]
    # Refused only for the code's missing query embedding, not for the bulk run.
    with pytest.raises(search_run.RunConflict, match="no current query embedding"):
        search_run.start_run(a)


@pytest.mark.parametrize("edit", ["definition", "rules", "restore"])
def test_change_during_bulk_run_cancels_it(codes, sessions, batch, edit):  # noqa: F811
    from app.services import rules, versions

    a = codes["A"]
    db_c, db_t = sessions
    with TaggingSession() as s:
        version_id = versions.save_version(s, "before").id
        rules.set_rules(s, a, ["inc"], [], source="user")
    run_id = search_run.create_run(db_t, a, bulk=True)
    search_run._cancel[("local", run_id)] = threading.Event()

    def on_call(n: int) -> None:
        if n != 1:
            return
        with TaggingSession() as s:
            if edit == "definition":
                edit_code(s, a, CodeEdit(definition="A changed definition of A."))
            elif edit == "rules":
                rules.set_rules(s, a, ["other"], [], source="user")
            else:
                versions.restore(s, version_id)
        assert search_run._cancel[("local", run_id)].is_set()

    client = FakeJev(lambda h, c: 0.0, on_call=on_call)
    search_run.run_search(db_c, db_t, run_id, client, random.Random(0))
    assert _status(run_id).status == "cancelled"
    assert len(client.bodies) == BATCH


def test_threshold_edit_during_bulk_run_does_not_cancel_it(codes, sessions, batch):  # noqa: F811
    a = codes["A"]
    db_c, db_t = sessions
    run_id = search_run.create_run(db_t, a, bulk=True)
    search_run._cancel[("local", run_id)] = threading.Event()

    def on_call(n: int) -> None:
        if n == 1:
            with TaggingSession() as s:
                edit_code(s, a, CodeEdit(threshold=0.7))

    search_run.run_search(db_c, db_t, run_id, FakeJev(lambda h, c: 0.0, on_call=on_call), random.Random(0))
    assert _status(run_id).status == "done"


def test_resume_recounts_positives_at_current_threshold(codes, sessions, corpus, batch, monkeypatch):  # noqa: F811
    a = codes["A"]
    run, first = _cancelled_bulk(sessions, a, score=lambda h, c: 0.6)
    assert run.summary["positives"] == len(first.bodies)
    with TaggingSession() as s:
        edit_code(s, a, CodeEdit(threshold=0.7))
    _resume(monkeypatch, run.id, score=lambda h, c: 0.6)
    assert _status(run.id).summary["positives"] == 0


def test_resume_refused_after_definition_change(codes, sessions, batch):  # noqa: F811
    a = codes["A"]
    run, _ = _cancelled_bulk(sessions, a)
    with TaggingSession() as s:
        edit_code(s, a, CodeEdit(definition="A new definition of A."))
    with pytest.raises(search_run.RunConflict, match="changed after this run started"):
        search_run.resume_bulk(run.id)
    assert _status(run.id).status == "cancelled"


def test_resume_refused_unless_cancelled_or_failed_bulk(codes, sessions, batch):  # noqa: F811
    run = _bulk(sessions, codes["A"], FakeJev(lambda h, c: 0.0))
    with pytest.raises(search_run.RunConflict, match="only a cancelled or failed run"):
        search_run.resume_bulk(run.id)
    _, db_t = sessions
    sample = search_run.create_run(db_t, None)
    db_t.get(SearchRun, sample).status = "cancelled"
    db_t.commit()
    with pytest.raises(search_run.RunConflict, match="not a bulk run"):
        search_run.resume_bulk(sample)
    with pytest.raises(search_run.RunNotFound):
        search_run.resume_bulk(10**9)


def test_current_bulk_run_ignores_runs_before_a_change(codes, sessions, batch):  # noqa: F811
    a = codes["A"]
    run = _bulk(sessions, a, FakeJev(lambda h, c: 0.0))
    _, db_t = sessions
    assert search_run.current_bulk_run(db_t, a).id == run.id
    assert search_run.current_bulk_run(db_t, codes["B"]) is None
    edit_code(db_t, a, CodeEdit(definition="A new definition of A."))
    assert search_run.current_bulk_run(db_t, a) is None


def test_find_more_refused_while_bulk_current(codes, sessions, batch):  # noqa: F811
    a = codes["A"]
    _bulk(sessions, a, FakeJev(lambda h, c: 0.0))
    with pytest.raises(search_run.RunConflict, match="every highlight already has a Jev call"):
        search_run.start_run(a)


def test_post_bulk_in_background(codes, corpus, batch, unlocked, monkeypatch):  # noqa: F811
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.0)
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)
    with TestClient(app) as c:
        assert c.post("/runs", json={"bulk": True}).status_code == 400
        resp = c.post("/runs", json={"code_id": a, "bulk": True})
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["run_id"]
        search_run.join(run_id, timeout=60)
        run = c.get(f"/runs/{run_id}").json()
        assert c.post("/runs", json={"code_id": a, "bulk": True}).status_code == 409
        assert c.post(f"/runs/{run_id}/cancel").status_code == 409
        assert c.post(f"/runs/{run_id}/resume").status_code == 409
        assert c.post("/runs/999999999/cancel").status_code == 404
        assert c.post("/runs/999999999/resume").status_code == 404
        overview = c.get("/runs/overview").json()
    assert run["status"] == "done"
    assert run["summary"]["answered"] == len(corpus)
    assert str(a) not in overview["samples"] and str(a) not in overview["find_more"]
    assert ("local", run_id) not in search_run._cancel


def test_post_cancel_and_resume_in_background(codes, corpus, batch, unlocked, monkeypatch):  # noqa: F811
    a = codes["A"]
    started = threading.Event()
    release = threading.Event()

    def on_call(n: int) -> None:
        if n == 1:
            started.set()
            release.wait(30)

    client = FakeJev(lambda h, c: 0.0, on_call=on_call)
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)
    with TestClient(app) as c:
        run_id = c.post("/runs", json={"code_id": a, "bulk": True}).json()["run_id"]
        assert started.wait(30)
        assert c.post(f"/runs/{run_id}/cancel").status_code == 202
        release.set()
        search_run.join(run_id, timeout=60)
        assert c.get(f"/runs/{run_id}").json()["status"] == "cancelled"
        assert c.post(f"/runs/{run_id}/resume").status_code == 202
        search_run.join(run_id, timeout=60)
        run = c.get(f"/runs/{run_id}").json()
    assert run["status"] == "done"
    assert run["summary"]["answered"] == len(corpus)
    assert len(client.bodies) == len(corpus)

