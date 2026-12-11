from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import TaggingSession
from app.main import app
from app.models import Code, Coding, DriftProposal, SearchRun
from app.services import judgments, search_run
from tests.test_search_run import (  # noqa: F401
    FakeJev,
    _finish,
    codes,
    concurrency,
    emb_dir,
    highlight_ids,
    sample_size,
)


def _proposal(code_id: int, proposed: dict) -> int:
    with TaggingSession() as s:
        code = s.get(Code, code_id)
        p = DriftProposal(
            code_id=code_id, status="suggested",
            base={"name": code.name, "definition": code.definition, "threshold": code.threshold,
                  "include": [], "exclude": []},
            proposed=proposed, rationale="test", tokens=1,
        )
        s.add(p)
        s.commit()
        return p.id


def _sample(c: TestClient, code_id: int) -> tuple[int, list[int]]:
    run_id = c.post("/runs", json={}).json()["run_id"]
    _finish(run_id)
    with TaggingSession() as s:
        return run_id, search_run.sample_highlight_ids(s, run_id, code_id)


def _asked(run_id: int, code_id: int) -> set[int]:
    with TaggingSession() as s:
        return set(s.scalars(select(Coding.highlight_id).where(Coding.run_id == run_id, Coding.code_id == code_id)))


def test_definition_accept_reruns_sample_and_judged(
    emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size  # noqa: F811
):
    a = codes["A"]
    # Jev called every highlight a miss before the change and a yes after it.
    calls = {"p": 0.1}
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: FakeJev(lambda h, c: calls["p"]))
    with TestClient(app) as c:
        first, sample = _sample(c, a)
        outside = next(h for h in highlight_ids if h not in sample)
        with TaggingSession() as s:
            judgments.judge(s, a, sample[:3], applied=True)  # corrected misses
            judgments.judge(s, a, [outside], applied=True)  # tagged without a Jev call
            before = judgments.agreement_current(s, a)
        assert (before["n"], before["skipped"], before["percent_match"]) == (3, 1, 0.0)
        calls["p"] = 0.9
        pid = _proposal(a, {"definition": "A sharper definition of A."})
        resp = c.post(f"/proposals/{pid}/accept", json={"parts": ["definition"]})
        assert resp.status_code == 200, resp.text
        resample = resp.json()["resample"]
        assert resample["started"] is True
        assert resample["highlights"] == len(sample) + 1
        _finish(resample["run_id"])
        overview = c.get("/runs/overview").json()
    rerun = resample["run_id"]
    assert _asked(rerun, a) == set(sample) | {outside}
    with TaggingSession() as s:
        summary = s.get(SearchRun, rerun).summary
        assert (summary["rescore_of"], summary["rescore_judged"], summary["after_proposal"]) == (first, True, pid)
        assert "skip_judged" not in summary
        # The rerun stands for the sample; the judged highlight outside it doesn't join it.
        assert search_run.sample_highlight_ids(s, rerun, a) == sample
        after = judgments.agreement_current(s, a)
    # Every verdict now has a call on the new wording, the earlier corrections included.
    assert (after["n"], after["skipped"], after["percent_match"]) == (4, 0, 1.0)
    assert overview["samples"][str(a)]["run_id"] == rerun


def test_rerun_skips_highlights_with_a_current_call(
    emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size  # noqa: F811
):
    a = codes["A"]
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: FakeJev(lambda h, c: 0.9))
    with TestClient(app) as c:
        _, sample = _sample(c, a)
        with TaggingSession() as s:
            judgments.judge(s, a, sample[:2], applied=False)
        assert c.patch(f"/codes/{a}", json={"definition": "Changed again."}).status_code == 200
    with TaggingSession() as s:
        # A call written after the change, as an accept exactly as tested writes.
        s.add(Coding(code_id=a, highlight_id=sample[0], conversation_id=0, is_ai_generated=True,
                     ai_probability=0.8, status="suggested", created_by=101,
                     ai_metadata={"model": "jev-latest", "run_id": None, "question_instructions_hash": "x"}))
        s.commit()
        rescore_of = judgments.latest_sample_run_id(s, a)
        assert search_run._rerun_targets(s, a, rescore_of, skip_current=True, pool_run=None) == sample[1:]
        # "Rerun sample" asks again regardless.
        assert search_run._rerun_targets(s, a, rescore_of, skip_current=False, pool_run=None) == sample


def test_threshold_only_accept_starts_nothing(emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size):  # noqa: F811
    a = codes["A"]
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: FakeJev(lambda h, c: 0.9))
    with TestClient(app) as c:
        first, _ = _sample(c, a)
        pid = _proposal(a, {"threshold": 0.7})
        resp = c.post(f"/proposals/{pid}/accept", json={"parts": ["threshold"]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["resample"] is None
        assert c.get("/runs/overview").json()["samples"][str(a)]["run_id"] == first


def test_accept_saved_when_rerun_cannot_start(emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size):  # noqa: F811
    a = codes["A"]
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: FakeJev(lambda h, c: 0.9))
    with TestClient(app) as c:
        _sample(c, a)
        with TaggingSession() as s:
            busy = SearchRun(status="running", requests=0, tokens_used=0, summary={"kind": "sample"})
            s.add(busy)
            s.commit()
            busy_id = busy.id
        try:
            pid = _proposal(a, {"definition": "Changed while another run is going."})
            resp = c.post(f"/proposals/{pid}/accept", json={"parts": ["definition"]})
        finally:
            with TaggingSession() as s:
                s.get(SearchRun, busy_id).status = "failed"
                s.commit()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "accepted"
    assert body["resample"]["started"] is False
    assert "already running" in body["resample"]["reason"]


def test_rerun_asks_judged_sample_highlights_too(
    emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size  # noqa: F811
):
    a = codes["A"]
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: FakeJev(lambda h, c: 0.9))
    with TestClient(app) as c:
        _, sample = _sample(c, a)
        with TaggingSession() as s:
            judgments.judge(s, a, sample, applied=True)
        pid = _proposal(a, {"definition": "Everything judged."})
        resample = c.post(f"/proposals/{pid}/accept", json={"parts": ["definition"]}).json()["resample"]
        _finish(resample["run_id"])
    assert resample["started"] is True and resample["highlights"] == len(sample)
    assert _asked(resample["run_id"], a) == set(sample)


def test_deck_keeps_its_order_after_a_rerun(
    emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size  # noqa: F811
):
    a = codes["A"]
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: FakeJev(lambda h, c: 0.9))
    with TestClient(app) as c:
        first, _ = _sample(c, a)
        before = c.get(f"/codes/{a}/review").json()["deck"]
        pid = _proposal(a, {"definition": "Same order please."})
        resample = c.post(f"/proposals/{pid}/accept", json={"parts": ["definition"]}).json()["resample"]
        _finish(resample["run_id"])
        after = c.get(f"/codes/{a}/review").json()["deck"]
        with TaggingSession() as s:
            assert search_run.root_sample_run_id(s, resample["run_id"]) == first
    assert len(before) > 1
    assert [r["highlight_id"] for r in after] == [r["highlight_id"] for r in before]
