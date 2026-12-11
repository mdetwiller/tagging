from __future__ import annotations

import hashlib
import random
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.main import app
from app.models import Code, Codebook, Coding, RunHighlight, SearchRun
from app.models_cortico import Highlight
from app.schemas import CodeEdit
from app.routers import runs as runs_router
from app.services import embeddings, judgments, search_run
from app.services.codebook_edit import edit_code
from app.services.jev import JevError

DIM = 8


class FakeJev:
    """Answers from a score function of (highlight_id, code_id); None means no answer."""

    def __init__(self, score, fail_on_call: int | None = None, on_call=None, fail_calls=(), fail_status: int = 503):
        self.score = score
        self.fail_on_call = fail_on_call
        self.fail_calls = set(fail_calls)
        self.fail_status = fail_status
        self.on_call = on_call
        self.bodies: list[dict] = []
        self._lock = threading.Lock()

    def judge(self, body: dict) -> dict:
        with self._lock:
            self.bodies.append(body)
            n = len(self.bodies)
        if self.on_call:
            self.on_call(n)
        if (self.fail_on_call is not None and n >= self.fail_on_call) or n in self.fail_calls:
            raise JevError(f"Jev returned {self.fail_status}: unavailable", self.fail_status)
        hid = body["state"]["highlight"]["id"]
        answers = {}
        for key in body["questions"]:
            p = self.score(hid, int(key[1:]))
            if p is not None:
                answers[key] = {"type": "noul", "noul": p}
        return {"answers": answers, "usage": {"input_tokens": 7}}


@pytest.fixture(scope="module")
def highlight_ids() -> list[int]:
    with CorticoSession() as s:
        return list(s.scalars(select(Highlight.id).order_by(Highlight.id)))


@pytest.fixture
def codes() -> dict[str, int]:
    """A new current codebook with codes A and B (and an older codebook's code stays out)."""
    with TaggingSession() as s:
        book = Codebook(name="search-run test")
        s.add(book)
        s.flush()
        ids = {}
        for name in ("A", "B"):
            code = Code(codebook_id=book.id, name=name, definition=f"Definition of {name}.")
            s.add(code)
            s.flush()
            ids[name] = code.id
        s.commit()
        return ids


@pytest.fixture
def sessions():
    db_c, db_t = CorticoSession(), TaggingSession()
    try:
        yield db_c, db_t
    finally:
        db_c.close()
        db_t.close()


@pytest.fixture
def concurrency(monkeypatch):
    def set_to(n: int) -> None:
        monkeypatch.setattr(get_config().search, "jev_concurrency", n)

    set_to(1)
    return set_to


@pytest.fixture
def sample_size(monkeypatch):
    def set_to(n: int) -> None:
        monkeypatch.setattr(get_config().search, "sample_size", n)

    set_to(12)
    return set_to


def _ranker(highlight_ids: list[int]):
    """Each code ranks every highlight, in a code-specific but fixed order."""

    def rank(code_id: int) -> list[int]:
        return sorted(highlight_ids, key=lambda h: hashlib.sha256(f"{code_id}:{h}".encode()).digest())

    return rank


def _run(sessions, scope: int | None, client, rank) -> SearchRun:
    db_c, db_t = sessions
    run_id = search_run.create_run(db_t, scope)
    if rank is None:
        search_run.run_search(db_c, db_t, run_id, client, random.Random(0))
    else:
        search_run.run_search(db_c, db_t, run_id, client, random.Random(0), rank=rank)
    db_t.expire_all()
    return db_t.get(SearchRun, run_id)


def _summary(run: SearchRun, code_id: int) -> dict:
    return run.summary["codes"][str(code_id)]


def _targets(db_t, run_id: int, code_id: int) -> list[RunHighlight]:
    return list(
        db_t.scalars(
            select(RunHighlight)
            .where(RunHighlight.run_id == run_id, RunHighlight.target_code_id == code_id)
            .order_by(RunHighlight.position)
        )
    )


def test_stops_at_ten_positives(codes, sessions, highlight_ids, concurrency):
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.9 if c == a else 0.0)
    run = _run(sessions, a, client, _ranker(highlight_ids))
    assert run.status == "done"
    assert run.summary["kind"] == "find_more"
    assert _summary(run, a) == {"positives": 10, "tries": 10, "hard_to_find": False}
    assert len(_targets(sessions[1], run.id, a)) == 10
    assert run.requests == 10
    assert run.tokens_used == 70


def test_late_positives_recorded_with_concurrency(codes, sessions, highlight_ids, concurrency):
    concurrency(4)
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.9 if c == a else 0.0)
    run = _run(sessions, a, client, _ranker(highlight_ids))
    # Batches of 4: the stop check passes at 8 positives, so a third batch runs.
    assert _summary(run, a) == {"positives": 12, "tries": 12, "hard_to_find": False}


def test_stops_at_200_tries(codes, sessions, highlight_ids, concurrency):
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.1)
    run = _run(sessions, a, client, _ranker(highlight_ids))
    assert _summary(run, a) == {"positives": 0, "tries": 200, "hard_to_find": True}


def test_every_fifth_is_random(codes, sessions, highlight_ids, concurrency):
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.0)
    run = _run(sessions, a, client, _ranker(highlight_ids))
    rows = _targets(sessions[1], run.id, a)
    assert [r.position for r in rows] == list(range(1, 201))
    for r in rows:
        assert r.picked_by == ("random" if r.position % 5 == 0 else "similarity"), r.position
    ranked = _ranker(highlight_ids)(a)
    random_ids = {r.highlight_id for r in rows if r.picked_by == "random"}
    expected = [h for h in ranked if h not in random_ids][:160]
    assert [r.highlight_id for r in rows if r.picked_by == "similarity"] == expected
    assert len({r.highlight_id for r in rows}) == 200


def test_skips_human_judged(codes, sessions, highlight_ids, concurrency):
    a = codes["A"]
    db_c, db_t = sessions
    ranked = _ranker(highlight_ids)(a)
    human = ranked[:3]
    for hid, status in zip(human, ("applied", "not_applied", "applied")):
        db_t.add(Coding(code_id=a, highlight_id=hid, conversation_id=1, status=status,
                        is_ai_generated=False, created_by=101))
    db_t.commit()
    client = FakeJev(lambda h, c: 0.0)
    run = _run(sessions, a, client, _ranker(highlight_ids))
    queued = {r.highlight_id for r in _targets(db_t, run.id, a)}
    assert queued.isdisjoint(human)
    assert _targets(db_t, run.id, a)[0].highlight_id == ranked[3]


def test_instructions_include_human_examples(codes, sessions, highlight_ids, concurrency):
    a = codes["A"]
    db_c, db_t = sessions
    applied_hid, rejected_hid = highlight_ids[10], highlight_ids[11]
    db_t.add(Coding(code_id=a, highlight_id=applied_hid, conversation_id=1, status="applied",
                    is_ai_generated=False, created_by=101))
    db_t.add(Coding(code_id=a, highlight_id=rejected_hid, conversation_id=1, status="not_applied",
                    is_ai_generated=False, created_by=101))
    # An AI row never counts as a human example.
    db_t.add(Coding(code_id=a, highlight_id=highlight_ids[12], conversation_id=1, status="suggested",
                    is_ai_generated=True, created_by=101))
    db_t.commit()
    texts = {h.id: h.text for h in db_c.scalars(select(Highlight).where(Highlight.id.in_(highlight_ids[10:13])))}
    client = FakeJev(lambda h, c: 0.9)
    _run(sessions, a, client, _ranker(highlight_ids))
    instructions = client.bodies[0]["questions"][f"c{a}"]["instructions"]
    fit, not_fit = instructions.split("Examples that do not fit:")
    first_words = lambda t: " ".join(t.split()[:10])  # noqa: E731
    assert first_words(texts[applied_hid]) in fit
    assert first_words(texts[rejected_hid]) in not_fit
    assert first_words(texts[highlight_ids[12]]) not in instructions


def test_code_instructions_sends_edge_cases_once(codes, sessions, highlight_ids):
    a = codes["A"]
    db_c, db_t = sessions
    accepted_hid = highlight_ids[20]
    edge_hids = highlight_ids[21:26]
    judgments.judge(db_t, a, [accepted_hid], True, db_c=db_c)
    for hid in edge_hids:  # oldest first
        judgments.judge(db_t, a, [hid], True, db_c=db_c, edge_case=True)
    texts = {h.id: h.text for h in db_c.scalars(select(Highlight).where(Highlight.id.in_(highlight_ids[20:26])))}
    first_words = lambda t: " ".join(t.split()[:10])  # noqa: E731
    instructions = search_run.code_instructions(db_t, db_t.get(Code, a), texts)
    fits, boundary = instructions.split("Borderline examples that still fit:")
    assert first_words(texts[accepted_hid]) in fits
    for hid in edge_hids[:2]:
        assert first_words(texts[hid]) not in instructions
    for hid in edge_hids[2:]:
        assert first_words(texts[hid]) in boundary
        assert first_words(texts[hid]) not in fits
    # A facilitator turn is not a boundary example.
    judgments.set_facilitator(db_t, [edge_hids[-1]], True)
    try:
        instructions = search_run.code_instructions(db_t, db_t.get(Code, a), texts)
        assert first_words(texts[edge_hids[-1]]) not in instructions
    finally:
        # Facilitator marks are global; other tests' pools count every highlight.
        judgments.set_facilitator(db_t, [edge_hids[-1]], False)


def test_missing_answer_no_null_row(codes, sessions, highlight_ids, concurrency):
    a, b = codes["A"], codes["B"]
    client = FakeJev(lambda h, c: 0.9 if c == a else None)
    run = _run(sessions, a, client, _ranker(highlight_ids))
    db_t = sessions[1]
    rows = list(db_t.scalars(select(Coding).where(Coding.run_id == run.id)))
    assert {r.code_id for r in rows} == {a}
    assert all(r.ai_probability is not None for r in rows)
    assert run.summary["missing_answers"] == 10


def test_ai_rows_are_suggested_with_metadata(codes, sessions, highlight_ids, concurrency):
    a, b = codes["A"], codes["B"]
    client = FakeJev(lambda h, c: 0.7 if c == a else 0.2)
    run = _run(sessions, a, client, _ranker(highlight_ids))
    db_c, db_t = sessions
    rows = list(db_t.scalars(select(Coding).where(Coding.run_id == run.id)))
    assert len(rows) == 20  # 10 highlights x 2 judge codes
    conversation_of = dict(db_c.execute(select(Highlight.id, Highlight.conversation_id)).all())
    hashes = {}
    for r in rows:
        assert r.status == "suggested" and r.is_ai_generated is True
        assert r.created_by == get_config().user_id
        assert r.conversation_id == conversation_of[r.highlight_id]
        assert r.ai_metadata["model"] == get_config().jev.model
        assert r.ai_metadata["run_id"] == run.id
        hashes.setdefault(r.code_id, set()).add(r.ai_metadata["question_instructions_hash"])
    assert all(len(h) == 1 for h in hashes.values())
    sent = client.bodies[0]["questions"]
    for code_id, (h,) in hashes.items():
        assert h == hashlib.sha256(sent[f"c{code_id}"]["instructions"].encode()).hexdigest()


def test_jev_failure_marks_run_failed(codes, sessions, highlight_ids, concurrency):
    # Every call from the fourth fails, so batches 4, 5 and 6 fail in a row and the run stops.
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.0, fail_on_call=4)
    db_c, db_t = sessions
    run_id = search_run.create_run(db_t, a)
    with pytest.raises(JevError):
        search_run.run_search(db_c, db_t, run_id, client, random.Random(0), rank=_ranker(highlight_ids))
    db_t.expire_all()
    run = db_t.get(SearchRun, run_id)
    assert run.status == "failed"
    assert "503" in run.summary["error"]
    assert run.finished_at is not None
    assert run.requests == 3
    assert len(client.bodies) == 6
    assert run.summary["failed_requests"] == 3
    rows = db_t.scalars(select(Coding).where(Coding.run_id == run_id)).all()
    assert len(rows) == 6  # three answered highlights x 2 judge codes


def test_single_jev_failure_continues(codes, sessions, highlight_ids, concurrency):
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.9 if c == a else 0.0, fail_calls={2, 5, 6})
    run = _run(sessions, a, client, _ranker(highlight_ids))
    assert run.status == "done"
    assert run.summary["failed_requests"] == 3
    assert _summary(run, a) == {"positives": 10, "tries": 13, "hard_to_find": False}
    assert run.requests == 10


def test_jev_401_fails_run_at_once(codes, sessions, highlight_ids, concurrency):
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.0, fail_calls={2}, fail_status=401)
    db_c, db_t = sessions
    run_id = search_run.create_run(db_t, a)
    with pytest.raises(JevError):
        search_run.run_search(db_c, db_t, run_id, client, random.Random(0), rank=_ranker(highlight_ids))
    db_t.expire_all()
    run = db_t.get(SearchRun, run_id)
    assert run.status == "failed"
    assert "401" in run.summary["error"]
    assert len(client.bodies) == 2
    assert run.requests == 1


# Sample runs


def _sampled(highlight_ids: list[int], n: int) -> list[int]:
    """The highlights a sample run with random.Random(0) draws, as _run uses."""
    return search_run.draw_sample(highlight_ids, n, random.Random(0))


def test_sample_judges_sample_size_against_all_codes(codes, sessions, highlight_ids, concurrency, sample_size):
    concurrency(4)
    a, b = codes["A"], codes["B"]
    client = FakeJev(lambda h, c: 0.0)
    run = _run(sessions, None, client, rank=None)
    db_t = sessions[1]
    assert run.status == "done"
    assert run.scope_code_id is None and run.summary["kind"] == "sample"
    sent = [body["state"]["highlight"]["id"] for body in client.bodies]
    assert sorted(sent) == sorted(_sampled(highlight_ids, 12))
    assert len(set(sent)) == 12
    assert all(set(body["questions"]) == {f"c{a}", f"c{b}"} for body in client.bodies)
    rows = db_t.scalars(select(Coding).where(Coding.run_id == run.id)).all()
    assert len(rows) == 24
    assert db_t.scalars(select(RunHighlight).where(RunHighlight.run_id == run.id)).first() is None
    assert run.requests == 12 and run.tokens_used == 84
    assert run.summary["codes"] == {
        str(a): {"positives": 0, "tries": 12, "few": True},
        str(b): {"positives": 0, "tries": 12, "few": True},
    }


def test_draw_sample_takes_all_when_snapshot_is_smaller():
    ids = [3, 1, 2]
    assert sorted(search_run.draw_sample(ids, 200, random.Random(0))) == [1, 2, 3]
    assert len(search_run.draw_sample(list(range(50)), 7, random.Random(0))) == 7


def test_every_sample_uses_the_codebooks_pool(codes, sessions, highlight_ids, concurrency, sample_size):
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.0)
    db_c, db_t = sessions
    first = search_run.create_run(db_t, None)
    search_run.run_search(db_c, db_t, first, client, random.Random(1))
    pool = search_run.run_highlight_ids(db_t, first)
    assert len(pool) == 12 and search_run.pool_run_id(db_t) == first
    # A later all-codes sample and a one-code sample, with other seeds, ask the same highlights.
    again = search_run.create_run(db_t, None)
    search_run.run_search(db_c, db_t, again, client, random.Random(2))
    one = search_run.create_run(db_t, a, fresh_sample=True)
    search_run.run_search(db_c, db_t, one, client, random.Random(3))
    assert search_run.run_highlight_ids(db_t, again) == pool
    assert search_run.run_highlight_ids(db_t, one) == pool
    assert search_run.pool_run_id(db_t) == first


def test_a_new_codebook_starts_a_new_pool(codes, sessions, highlight_ids, concurrency, sample_size):
    client = FakeJev(lambda h, c: 0.0)
    db_c, db_t = sessions
    first = search_run.create_run(db_t, None)
    search_run.run_search(db_c, db_t, first, client, random.Random(1))
    db_t.add(Codebook(name="newer"))
    db_t.commit()
    assert search_run.pool_run_id(db_t) is None


def test_rerun_moves_a_code_onto_the_pool(codes, sessions, highlight_ids, concurrency, sample_size):
    """A code whose sample was drawn before the pool rule (its own fresh draw) reruns on the pool."""
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.0)
    db_c, db_t = sessions
    pool_run = search_run.create_run(db_t, None)
    search_run.run_search(db_c, db_t, pool_run, client, random.Random(1))
    pool = search_run.run_highlight_ids(db_t, pool_run)
    # The code's own earlier draw, as a one-code sample made before every sample used the pool.
    own = search_run.create_run(db_t, a, fresh_sample=True)
    elsewhere = [h for h in highlight_ids if h not in pool][:12]
    for h in elsewhere:
        db_t.add(Coding(code_id=a, highlight_id=h, conversation_id=1, status="suggested", is_ai_generated=True,
                        ai_probability=0.1, created_by=101, run_id=own))
    db_t.get(SearchRun, own).status = "done"
    db_t.commit()
    assert search_run.sample_highlight_ids(db_t, own, a) == elsewhere
    rerun = search_run.create_run(db_t, a, rescore_of=own)
    assert db_t.get(SearchRun, rerun).summary["pool_run"] == pool_run
    search_run.run_search(db_c, db_t, rerun, client, random.Random(0))
    assert set(search_run.run_highlight_ids(db_t, rerun)) == set(pool)
    assert search_run.sample_highlight_ids(db_t, rerun, a) == pool
    assert search_run.root_sample_run_id(db_t, rerun) == pool_run


def test_sample_positives_and_few_skip_human_judged(codes, sessions, highlight_ids, concurrency, sample_size):
    a, b = codes["A"], codes["B"]
    db_t = sessions[1]
    picked = _sampled(highlight_ids, 12)
    db_t.add(Coding(code_id=a, highlight_id=picked[0], conversation_id=1, status="not_applied",
                    is_ai_generated=False, created_by=101))
    db_t.commit()
    # A fires on every highlight, B on three; one of A's is already human-judged.
    fires_b = set(picked[:3])
    client = FakeJev(lambda h, c: 0.9 if c == a or (c == b and h in fires_b) else 0.1)
    run = _run(sessions, None, client, rank=None)
    assert run.summary["codes"][str(a)] == {"positives": 11, "tries": 12, "few": False}
    assert run.summary["codes"][str(b)] == {"positives": 3, "tries": 12, "few": True}
    # The human-judged highlight still gets its AI row.
    ai = db_t.scalars(
        select(Coding).where(Coding.run_id == run.id, Coding.code_id == a, Coding.highlight_id == picked[0])
    ).all()
    assert len(ai) == 1 and ai[0].ai_probability == 0.9


def test_sample_missing_answers_not_counted_as_tries(codes, sessions, highlight_ids, concurrency, sample_size):
    a, b = codes["A"], codes["B"]
    client = FakeJev(lambda h, c: 0.9 if c == a else None)
    run = _run(sessions, None, client, rank=None)
    assert run.summary["missing_answers"] == 12
    # A code with no answers is not listed, so the run is not its current sample.
    assert str(b) not in run.summary["codes"]
    assert run.summary["codes"][str(a)]["tries"] == 12


def test_sample_single_failure_continues(codes, sessions, highlight_ids, concurrency, sample_size):
    client = FakeJev(lambda h, c: 0.0, fail_calls={2, 5})
    run = _run(sessions, None, client, rank=None)
    assert run.status == "done"
    assert run.summary["failed_requests"] == 2
    assert run.requests == 10
    assert len(client.bodies) == 12


def test_sample_fails_after_three_failed_batches(codes, sessions, highlight_ids, concurrency, sample_size):
    client = FakeJev(lambda h, c: 0.0, fail_on_call=4)
    db_c, db_t = sessions
    run_id = search_run.create_run(db_t, None)
    with pytest.raises(JevError):
        search_run.run_search(db_c, db_t, run_id, client, random.Random(0))
    db_t.expire_all()
    run = db_t.get(SearchRun, run_id)
    assert run.status == "failed"
    assert run.summary["kind"] == "sample" and "503" in run.summary["error"]
    assert run.requests == 3 and len(client.bodies) == 6


def test_retire_during_sample_uses_snapshot(codes, sessions, highlight_ids, concurrency, sample_size):
    a, b = codes["A"], codes["B"]

    def retire_b(n: int) -> None:
        if n == 3:
            with TaggingSession() as s:
                edit_code(s, b, CodeEdit(status="RETIRED"))

    client = FakeJev(lambda h, c: 0.0, on_call=retire_b)
    run = _run(sessions, None, client, rank=None)
    assert run.status == "done"
    db_t = sessions[1]
    assert db_t.get(Code, b).status == "RETIRED"
    b_rows = db_t.scalars(select(Coding).where(Coding.run_id == run.id, Coding.code_id == b)).all()
    assert len(b_rows) == 12
    assert run.summary["codes"][str(b)]["tries"] == 12


# Background start and routes


@pytest.fixture
def emb_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TAGGING_EMBEDDINGS_DIR", str(tmp_path / "embeddings"))
    get_config.cache_clear()
    embeddings.clear_cache()
    yield
    get_config.cache_clear()
    embeddings.clear_cache()


class HashEmbedder:
    def embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        return [[b - 128.0 for b in hashlib.sha256(t.encode()).digest()[:DIM]] for t in texts], 0


def _embed_everything() -> None:
    with CorticoSession() as db_c, TaggingSession() as db_t:
        embeddings.embed_all(db_c, db_t, HashEmbedder())


def _finish(run_id: int) -> None:
    search_run.join(run_id, timeout=30)


def test_find_more_without_embeddings_409(emb_dir, codes):
    with TestClient(app) as c:
        resp = c.post("/runs", json={"code_id": codes["A"]})
    assert resp.status_code == 409
    assert "embed" in resp.json()["detail"].lower()


def test_second_run_409(emb_dir, codes):
    _embed_everything()
    with TestClient(app) as c, TaggingSession() as s:
        running = SearchRun(status="running")
        s.add(running)
        s.commit()
        try:
            resp = c.post("/runs", json={"code_id": codes["A"]})
            assert resp.status_code == 409
            assert "already running" in resp.json()["detail"]
        finally:
            running.status = "failed"
            s.commit()


def test_post_run_in_background(emb_dir, codes, highlight_ids, monkeypatch, concurrency):
    _embed_everything()
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.9 if c == a else 0.0)
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)
    with TestClient(app) as c:
        resp = c.post("/runs", json={"code_id": a})
        assert resp.status_code == 202
        run_id = resp.json()["run_id"]
        _finish(run_id)
        body = c.get(f"/runs/{run_id}").json()
        latest = c.get("/runs/latest").json()
    assert body["status"] == "done"
    assert body["requests"] == 10 and body["tokens_used"] == 70
    assert body["summary"]["kind"] == "find_more"
    assert body["summary"]["codes"][str(a)] == {"positives": 10, "tries": 10, "hard_to_find": False}
    assert latest["id"] == run_id


def test_sample_run_without_embeddings(emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size):
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.0)
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)
    with TestClient(app) as c:
        resp = c.post("/runs", json={})
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["run_id"]
        _finish(run_id)
        body = c.get(f"/runs/{run_id}").json()
        overview = c.get("/runs/overview").json()
    assert body["status"] == "done" and body["requests"] == 12
    assert body["summary"]["kind"] == "sample"
    assert overview["sample_size"] == 12
    assert overview["samples"][str(a)] == {"run_id": run_id, "positives": 0, "tries": 12, "few": True}


def test_second_sample_run_409(emb_dir, codes):
    with TestClient(app) as c, TaggingSession() as s:
        running = SearchRun(status="running")
        s.add(running)
        s.commit()
        try:
            resp = c.post("/runs", json={})
            assert resp.status_code == 409
            assert "already running" in resp.json()["detail"]
        finally:
            running.status = "failed"
            s.commit()


def test_sample_run_without_active_codes_409():
    with TaggingSession() as s:
        s.add(Codebook(name="empty"))
        s.commit()
    with TestClient(app) as c:
        resp = c.post("/runs", json={})
    assert resp.status_code == 409
    assert "no active codes" in resp.json()["detail"]


def test_overview_latest_find_more_per_code(codes):
    a = codes["A"]
    with TaggingSession() as s:
        old = SearchRun(scope_code_id=a, status="done", summary={"kind": "find_more"})
        new = SearchRun(scope_code_id=a, status="done", summary={"kind": "find_more"})
        legacy = SearchRun(scope_code_id=None, status="done", summary={"codes": {}})
        s.add_all([old, new, legacy])
        s.commit()
        new_id, legacy_id = new.id, legacy.id
    with TestClient(app) as c:
        body = c.get("/runs/overview").json()
    assert body["find_more"][str(a)]["id"] == new_id
    # A pre-sample all-codes run (no kind) is not a sample run.
    assert all(v["run_id"] != legacy_id for v in body["samples"].values())


@pytest.mark.parametrize("fail_status", [503, 401])
def test_failed_sample_without_answers_keeps_previous_sample(
    codes, sessions, highlight_ids, concurrency, sample_size, fail_status
):
    a = codes["A"]
    db_c, db_t = sessions
    first = _run(sessions, None, FakeJev(lambda h, c: 0.9 if c == a else 0.0), rank=None)
    # 503 fails three batches in a row; 401 fails on the first request.
    failing = FakeJev(lambda h, c: 0.0, fail_on_call=1, fail_status=fail_status)
    second = search_run.create_run(db_t, None)
    with pytest.raises(JevError):
        search_run.run_search(db_c, db_t, second, failing, random.Random(1))
    db_t.expire_all()
    assert db_t.get(SearchRun, second).status == "failed"
    assert len(failing.bodies) == (3 if fail_status == 503 else 1)
    with TestClient(app) as c:
        review = c.get(f"/codes/{a}/review").json()
        overview = c.get("/runs/overview").json()
    assert review["sample_run_id"] == first.id
    assert len(review["found"]) == 12
    assert overview["samples"][str(a)] == {"run_id": first.id, "positives": 12, "tries": 12, "few": False}


def test_running_sample_is_not_current(codes, sessions, highlight_ids, concurrency, sample_size):
    a = codes["A"]
    db_t = sessions[1]
    first = _run(sessions, None, FakeJev(lambda h, c: 0.0), rank=None)
    running = SearchRun(
        status="running",
        summary={"kind": "sample", "codes": {str(a): {"positives": 1, "tries": 1, "few": True}}},
    )
    db_t.add(running)
    db_t.commit()
    # Called directly: a TestClient's startup marks thread-less running runs failed.
    try:
        assert judgments.review(db_t, sessions[0], a)["sample_run_id"] == first.id
        assert runs_router.overview(db_t)["samples"][str(a)]["run_id"] == first.id
    finally:
        running.status = "failed"
        db_t.commit()


def test_background_failure_marks_run_failed(emb_dir, codes, monkeypatch, concurrency):
    _embed_everything()

    def no_key():
        raise JevError("TYPESAFE_API_KEY is not set")

    monkeypatch.setattr(search_run, "HttpJevClient", no_key)
    with TestClient(app) as c:
        run_id = c.post("/runs", json={"code_id": codes["A"]}).json()["run_id"]
        _finish(run_id)
        body = c.get(f"/runs/{run_id}").json()
    assert body["status"] == "failed"
    assert "TYPESAFE_API_KEY" in body["summary"]["error"]
    assert body["summary"]["kind"] == "find_more"


def test_post_run_unknown_or_retired_code(emb_dir, codes):
    _embed_everything()
    with TestClient(app) as c:
        assert c.post("/runs", json={"code_id": 10_000_000}).status_code == 404
        with TaggingSession() as s:
            edit_code(s, codes["B"], CodeEdit(status="RETIRED"))
        assert c.post("/runs", json={"code_id": codes["B"]}).status_code == 409


def test_get_unknown_run_404():
    with TestClient(app) as c:
        assert c.get("/runs/10000000").status_code == 404


# Sample reruns for one code


def _rescore(sessions, code_id: int, client) -> SearchRun:
    db_c, db_t = sessions
    rescore_of = judgments.latest_sample_run_id(db_t, code_id)
    run_id = search_run.create_run(db_t, code_id, rescore_of=rescore_of)
    search_run.run_search(db_c, db_t, run_id, client, random.Random(0))
    db_t.expire_all()
    return db_t.get(SearchRun, run_id)


def test_rescore_asks_one_code_on_the_same_highlights(codes, sessions, highlight_ids, concurrency, sample_size):
    a, b = codes["A"], codes["B"]
    db_t = sessions[1]
    first = _run(sessions, None, FakeJev(lambda h, c: 0.1), rank=None)
    sampled = search_run.sample_highlight_ids(db_t, first.id, a)
    human = sampled[0]
    db_t.add(Coding(code_id=a, highlight_id=human, conversation_id=1, status="applied",
                    is_ai_generated=False, created_by=101))
    db_t.commit()

    client = FakeJev(lambda h, c: 0.9)
    run = _rescore(sessions, a, client)
    assert run.status == "done" and run.scope_code_id is None
    assert run.summary["kind"] == "sample" and run.summary["rescore_of"] == first.id
    assert all(set(body["questions"]) == {f"c{a}"} for body in client.bodies)
    assert [body["state"]["highlight"]["id"] for body in client.bodies] == sampled
    assert search_run.sample_highlight_ids(db_t, run.id, a) == sampled
    assert run.summary["codes"] == {str(a): {"positives": 11, "tries": 12, "few": False}}

    # A becomes the rerun's code; B keeps the first sample, and the human verdict stays.
    assert judgments.latest_sample_run_id(db_t, a) == run.id
    assert judgments.latest_sample_run_id(db_t, b) == first.id
    latest = judgments.latest_by_pair(db_t, [a], [human])[(a, human)]
    assert latest.ai_probability == 0.9
    assert db_t.scalars(
        select(Coding.status).where(Coding.code_id == a, Coding.highlight_id == human, Coding.is_ai_generated.is_(False))
    ).all() == ["applied"]


def test_rescore_skips_facilitator_turns(codes, sessions, highlight_ids, concurrency, sample_size):
    from app.models import HighlightMark

    a = codes["A"]
    db_t = sessions[1]
    first = _run(sessions, None, FakeJev(lambda h, c: 0.1), rank=None)
    sampled = search_run.sample_highlight_ids(db_t, first.id, a)
    db_t.add(HighlightMark(highlight_id=sampled[0], kind="facilitator", active=True, created_by=101))
    db_t.commit()
    client = FakeJev(lambda h, c: 0.9)
    try:
        _rescore(sessions, a, client)
    finally:
        db_t.add(HighlightMark(highlight_id=sampled[0], kind="facilitator", active=False, created_by=101))
        db_t.commit()
    assert [body["state"]["highlight"]["id"] for body in client.bodies] == sampled[1:]


def test_post_rescore_needs_a_sample_and_a_code(emb_dir, codes):
    with TestClient(app) as c:
        missing_code = c.post("/runs", json={"rescore_sample": True})
        no_sample = c.post("/runs", json={"code_id": codes["A"], "rescore_sample": True})
    assert missing_code.status_code == 400
    assert no_sample.status_code == 409 and "no sample" in no_sample.json()["detail"]


def test_post_rescore_in_background(emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size):
    a, b = codes["A"], codes["B"]
    client = FakeJev(lambda h, c: 0.0)
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)
    with TestClient(app) as c:
        first = c.post("/runs", json={}).json()["run_id"]
        _finish(first)
        resp = c.post("/runs", json={"code_id": a, "rescore_sample": True})
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["run_id"]
        _finish(run_id)
        overview = c.get("/runs/overview").json()
    assert overview["samples"][str(a)]["run_id"] == run_id
    assert overview["samples"][str(b)]["run_id"] == first
    assert str(a) not in overview["find_more"]


def test_rerun_sample_also_asks_judged_highlights(emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size):
    from app.services import judgments

    a = codes["A"]
    client = FakeJev(lambda h, c: 0.9)
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)
    with TestClient(app) as c:
        first = c.post("/runs", json={}).json()["run_id"]
        _finish(first)
        with TaggingSession() as s:
            sample = search_run.sample_highlight_ids(s, first, a)
            outside = next(h for h in highlight_ids if h not in sample)
            judgments.judge(s, a, [sample[0], outside], applied=True)
        client.bodies.clear()
        run_id = c.post("/runs", json={"code_id": a, "rescore_sample": True}).json()["run_id"]
        _finish(run_id)
    sent = [body["state"]["highlight"]["id"] for body in client.bodies]
    assert sorted(sent) == sorted([*sample, outside])
    assert all(set(body["questions"]) == {f"c{a}"} for body in client.bodies)
    with TaggingSession() as s:
        run = s.get(SearchRun, run_id)
        assert run.summary["rescore_judged"] is True and "after_proposal" not in run.summary
        # The judged highlight outside the sample gets a call but doesn't join the sample.
        assert search_run.sample_highlight_ids(s, run_id, a) == sample


# Fresh sample runs for one code


def _code_sample(sessions, code_id: int, client) -> SearchRun:
    db_c, db_t = sessions
    run_id = search_run.create_run(db_t, code_id, fresh_sample=True)
    search_run.run_search(db_c, db_t, run_id, client, random.Random(0))
    db_t.expire_all()
    return db_t.get(SearchRun, run_id)


def test_code_sample_asks_only_that_code(codes, sessions, highlight_ids, concurrency, sample_size):
    a = codes["A"]
    client = FakeJev(lambda h, c: 0.9)
    run = _code_sample(sessions, a, client)
    assert run.status == "done" and run.scope_code_id is None
    assert run.summary["kind"] == "sample" and run.summary["code_id"] == a
    assert "rescore_of" not in run.summary
    assert len(client.bodies) == 12
    assert all(set(body["questions"]) == {f"c{a}"} for body in client.bodies)
    sent = [body["state"]["highlight"]["id"] for body in client.bodies]
    assert sorted(sent) == sorted(_sampled(highlight_ids, 12))
    assert run.summary["codes"] == {str(a): {"positives": 12, "tries": 12, "few": False}}


def test_code_sample_asks_a_complete_code(codes, sessions, highlight_ids, concurrency, sample_size):
    from app.models import CodeCompletion

    a = codes["A"]
    db_t = sessions[1]
    db_t.add(CodeCompletion(code_id=a, action="completed", created_by=101))
    db_t.commit()
    client = FakeJev(lambda h, c: 0.1)
    _code_sample(sessions, a, client)
    assert len(client.bodies) == 12
    assert all(set(body["questions"]) == {f"c{a}"} for body in client.bodies)


def test_code_sample_becomes_only_that_codes_sample(codes, sessions, highlight_ids, concurrency, sample_size):
    a, b = codes["A"], codes["B"]
    db_t = sessions[1]
    first = _run(sessions, None, FakeJev(lambda h, c: 0.1), rank=None)
    run = _code_sample(sessions, a, FakeJev(lambda h, c: 0.9))
    current = judgments.current_samples(db_t)
    assert current[a][0] == run.id
    assert current[b][0] == first.id


def test_code_sample_skips_facilitator_turns(codes, sessions, highlight_ids, concurrency, sample_size):
    from app.models import HighlightMark

    a = codes["A"]
    db_t = sessions[1]
    facilitator = _sampled(highlight_ids, 12)[0]
    db_t.add(HighlightMark(highlight_id=facilitator, kind="facilitator", active=True, created_by=101))
    db_t.commit()
    client = FakeJev(lambda h, c: 0.9)
    try:
        _code_sample(sessions, a, client)
    finally:
        db_t.add(HighlightMark(highlight_id=facilitator, kind="facilitator", active=False, created_by=101))
        db_t.commit()
    sent = [body["state"]["highlight"]["id"] for body in client.bodies]
    assert facilitator not in sent and len(sent) == 12


def test_code_sample_refused_while_running(emb_dir, codes):
    with TestClient(app) as c, TaggingSession() as s:
        running = SearchRun(status="running")
        s.add(running)
        s.commit()
        try:
            resp = c.post("/runs", json={"code_id": codes["A"], "sample": True})
            assert resp.status_code == 409
            assert "already running" in resp.json()["detail"]
        finally:
            running.status = "failed"
            s.commit()


def test_post_code_sample_validation(emb_dir, codes):
    a = codes["A"]
    with TestClient(app) as c:
        no_code = c.post("/runs", json={"sample": True})
        with_bulk = c.post("/runs", json={"code_id": a, "sample": True, "bulk": True})
        with_rescore = c.post("/runs", json={"code_id": a, "sample": True, "rescore_sample": True})
        unknown = c.post("/runs", json={"code_id": 999999, "sample": True})
    assert no_code.status_code == 400
    assert with_bulk.status_code == 400
    assert with_rescore.status_code == 400
    assert unknown.status_code == 404


def test_post_code_sample_retired_code_409(emb_dir, codes):
    a = codes["A"]
    with TaggingSession() as s:
        edit_code(s, a, CodeEdit(status="RETIRED"))
    with TestClient(app) as c:
        resp = c.post("/runs", json={"code_id": a, "sample": True})
    assert resp.status_code == 409 and "not an active code" in resp.json()["detail"]


def test_post_code_sample_in_background(emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size):
    a, b = codes["A"], codes["B"]
    client = FakeJev(lambda h, c: 0.0)
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)
    with TestClient(app) as c:
        first = c.post("/runs", json={}).json()["run_id"]
        _finish(first)
        resp = c.post("/runs", json={"code_id": a, "sample": True})
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["run_id"]
        _finish(run_id)
        overview = c.get("/runs/overview").json()
    assert overview["samples"][str(a)]["run_id"] == run_id
    assert overview["samples"][str(b)]["run_id"] == first
    assert str(a) not in overview["find_more"]
