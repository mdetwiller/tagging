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


def test_definition_accept_reruns_sample_skipping_judged(
    emb_dir, codes, highlight_ids, monkeypatch, concurrency, sample_size  # noqa: F811
):
    a = codes["A"]
    monkeypatch.setattr(search_run, "HttpJevClient", lambda: FakeJev(lambda h, c: 0.9))
    with TestClient(app) as c:
        first, sample = _sample(c, a)
        judged = sample[:3]
        with TaggingSession() as s:
            judgments.judge(s, a, judged, applied=False)
        pid = _proposal(a, {"definition": "A sharper definition of A."})
        resp = c.post(f"/proposals/{pid}/accept", json={"parts": ["definition"]})
        assert resp.status_code == 200, resp.text
        resample = resp.json()["resample"]
        assert resample["started"] is True
        assert resample["highlights"] == len(sample) - 3
        _finish(resample["run_id"])
        overview = c.get("/runs/overview").json()
    rerun = resample["run_id"]
    assert _asked(rerun, a) == set(sample) - set(judged)
    with TaggingSession() as s:
        summary = s.get(SearchRun, rerun).summary
        assert (summary["rescore_of"], summary["skip_judged"], summary["after_proposal"]) == (first, True, pid)
        # The rerun stands for the whole sample, so judged highlights stay in the review.
        assert search_run.sample_highlight_ids(s, rerun, a) == sample
    assert overview["samples"][str(a)]["run_id"] == rerun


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


def test_no_rerun_when_every_sample_highlight_is_judged(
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
    assert resample == {"started": False, "reason": "Every highlight in the code's sample has a verdict."}
