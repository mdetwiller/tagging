from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.main import app
from app.models import Code, CodeCompletion, CodeRules, Coding, SearchRun
from app.models_cortico import Highlight
from app.schemas import CodeEdit
from app.services import bulk_state, completion, judgments, search_run
from app.services.codebook_edit import edit_code
from tests.test_judgments import codes  # noqa: F401

CORPUS = 20


def _ago(minutes: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


@pytest.fixture(scope="module")
def highlights() -> list[tuple[int, int]]:
    """(highlight_id, conversation_id) for the first CORPUS snapshot highlights."""
    with CorticoSession() as s:
        return list(
            s.execute(select(Highlight.id, Highlight.conversation_id).order_by(Highlight.id).limit(CORPUS))
        )


@pytest.fixture(autouse=True)
def small_corpus(highlights, monkeypatch):
    """Bulk state sees only the first CORPUS highlights, so review counts are small and exact."""
    full = search_run.corpus
    keep = {h for h, _ in highlights}
    monkeypatch.setattr(search_run, "corpus", lambda db_c: {h: v for h, v in full(db_c).items() if h in keep})


@pytest.fixture
def db():
    with TaggingSession() as s:
        yield s


@pytest.fixture
def db_c():
    with CorticoSession() as s:
        yield s


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def unlocked(monkeypatch):
    monkeypatch.setattr(get_config().bulk, "clean_streak", 0)


@pytest.fixture
def facilitator():
    marked: list[int] = []

    def mark(ids: list[int]) -> None:
        with TaggingSession() as s:
            judgments.set_facilitator(s, ids, True)
        marked.extend(ids)

    yield mark
    if marked:
        with TaggingSession() as s:
            judgments.set_facilitator(s, marked, False)


def _run(db, code_id: int, status: str = "done", total: int = 5, answered: int = 5, kind: str = "bulk") -> int:
    run = SearchRun(
        scope_code_id=None, status=status, started_at=_ago(120),
        finished_at=None if status == "running" else _ago(60),
        summary={"kind": kind, "code_id": code_id, "total": total, "answered": answered},
    )
    db.add(run)
    db.commit()
    return run.id


def _ai(db, code_id: int, highlight: tuple[int, int], p: float, run_id: int | None, minutes_ago: int = 90) -> None:
    db.add(
        Coding(
            code_id=code_id, highlight_id=highlight[0], conversation_id=highlight[1],
            is_ai_generated=True, ai_probability=p, status="suggested",
            created_by=get_config().user_id, run_id=run_id, created_at=_ago(minutes_ago),
        )
    )
    db.commit()


def _human(db, code_id: int, highlight: tuple[int, int], applied: bool, minutes_ago: int) -> None:
    db.add(
        Coding(
            code_id=code_id, highlight_id=highlight[0], conversation_id=highlight[1],
            is_ai_generated=False, status="applied" if applied else "not_applied",
            created_by=get_config().user_id, created_at=_ago(minutes_ago),
        )
    )
    db.commit()


def _bulk_with(db, code_id: int, highlights, ps: list[float], **run_kwargs) -> int:
    run_id = _run(db, code_id, **run_kwargs)
    for h, p in zip(highlights, ps):
        _ai(db, code_id, h, p, run_id)
    return run_id


def _state(db, db_c, code_id: int) -> dict:
    db.expire_all()
    return bulk_state.state(db, db_c, code_id)


def test_state_progression(db, db_c, codes, highlights, monkeypatch):  # noqa: F811
    a = codes["A"]
    s = _state(db, db_c, a)
    assert s["state"] == "locked"
    assert s["unlock"]["unlocked"] is False
    assert s["run"] is None and s["totals"] is None
    assert s["complete"] is False

    monkeypatch.setattr(get_config().bulk, "clean_streak", 0)
    assert _state(db, db_c, a)["state"] == "ready"

    run_id = _run(db, a, status="running")
    assert _state(db, db_c, a)["state"] == "running"
    run = db.get(SearchRun, run_id)
    run.status, run.finished_at = "done", _ago(60)
    db.commit()
    s = _state(db, db_c, a)
    assert s["state"] == "done"
    assert s["run"]["id"] == run_id

    _ai(db, a, highlights[0], 0.9, run_id)
    judgments.judge(db, a, [highlights[0][0]], applied=False)
    assert _state(db, db_c, a)["corrections"]["count"] == 1
    db.add(CodeRules(code_id=a, include=["x"], exclude=[], source="user"))
    db.commit()
    s = _state(db, db_c, a)
    assert s["state"] == "stale"
    # The old run and its totals stay visible, marked out of date; corrections need a current run.
    assert s["run"]["id"] == run_id
    assert s["totals"] == {"above": 1, "below": 0, "unanswered": 0}
    assert s["corrections"] == {"count": 0, "highlight_ids": [], "warn": False}
    assert s["review_counts"]["corrections_since_bulk"] == 0
    assert s["unlock"]["unlocked"] is True


def test_interrupted_when_cancelled_or_failed(db, db_c, codes, unlocked):  # noqa: F811
    _run(db, codes["A"], status="cancelled", total=5, answered=2)
    _run(db, codes["B"], status="failed", total=5, answered=2)
    for name in ("A", "B"):
        assert _state(db, db_c, codes[name])["state"] == "interrupted"


def test_done_with_gaps_is_done(db, db_c, codes, unlocked):  # noqa: F811
    c = codes["C"]
    _run(db, c, status="done", total=5, answered=4)
    s = _state(db, db_c, c)
    assert s["state"] == "done"
    assert s["totals"]["unanswered"] == 1


def test_running_while_stale_is_running(db, db_c, codes, unlocked):  # noqa: F811
    a = codes["A"]
    _run(db, a, status="running")
    db.add(CodeRules(code_id=a, include=["x"], exclude=[], source="user"))
    db.commit()
    assert search_run.current_bulk_run(db, a) is None
    assert _state(db, db_c, a)["state"] == "running"
    assert bulk_state.overview(db, db_c)[str(a)]["state"] == "running"


def test_overview_unlock_for_stale_codes(db, db_c, codes, monkeypatch):  # noqa: F811
    a = codes["A"]
    _run(db, a)
    db.add(CodeRules(code_id=a, include=["x"], exclude=[], source="proposal"))
    db.commit()
    entry = bulk_state.overview(db, db_c)[str(a)]
    assert (entry["state"], entry["unlocked"]) == ("stale", False)
    monkeypatch.setattr(get_config().bulk, "clean_streak", 0)
    entry = bulk_state.overview(db, db_c)[str(a)]
    assert (entry["state"], entry["unlocked"]) == ("stale", True)


def test_overview_totals_split_at_threshold_and_hidden_when_stale(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.6, 0.2], total=4, answered=3)
    assert bulk_state.overview(db, db_c)[str(a)]["totals"] == {"above": 2, "below": 1, "unanswered": 1}
    db.add(CodeRules(code_id=a, include=["x"], exclude=[], source="proposal"))
    db.commit()
    db.expire_all()
    entry = bulk_state.overview(db, db_c)[str(a)]
    assert (entry["state"], entry["totals"]) == ("stale", None)


def test_corrections_baseline_is_first_finish(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    run_id = _bulk_with(db, a, highlights, [0.9, 0.9], total=3, answered=2)
    run = db.get(SearchRun, run_id)
    run.summary = {**run.summary, "first_finished_at": _ago(60).isoformat()}
    db.commit()
    _human(db, a, highlights[0], False, minutes_ago=30)  # between the first finish and a resume's
    run.finished_at = _ago(10)
    db.commit()
    assert bulk_state.corrections(db, a) == [highlights[0][0]]
    # Without first_finished_at the later finish would hide it.
    run.summary = {k: v for k, v in run.summary.items() if k != "first_finished_at"}
    db.commit()
    assert bulk_state.corrections(db, a) == []


def test_totals_split_at_threshold(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.6, 0.5, 0.3, 0.1], total=7, answered=5)
    assert _state(db, db_c, a)["totals"] == {"above": 3, "below": 2, "unanswered": 2}


def test_totals_leave_out_facilitator_turns(db, db_c, codes, highlights, facilitator):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.6, 0.3, 0.1])
    before = _state(db, db_c, a)["totals"]
    facilitator([highlights[0][0]])
    after = _state(db, db_c, a)["totals"]
    assert after["above"] + after["below"] == before["above"] + before["below"] - 1
    assert after == {"above": 1, "below": 2, "unanswered": 0}


def test_review_counts_buckets(db, db_c, codes, highlights, facilitator):  # noqa: F811
    a, b = codes["A"], codes["B"]
    run_id = _bulk_with(db, a, highlights, [0.1, 0.9, 0.9, 0.2, 0.9])
    facilitator([highlights[4][0]])
    _human(db, a, highlights[0], True, minutes_ago=10)
    _human(db, a, highlights[1], False, minutes_ago=10)
    _ai(db, b, highlights[5], 0.9, None)  # another code's row leaves highlight 5 unanswered for A
    counts = bulk_state.review_counts(db, db_c, a)
    assert counts == {
        "human_applied": 1, "human_not_applied": 1, "ai_applied": 1, "ai_not_applied": 1,
        "unanswered": CORPUS - 5, "corrections_since_bulk": 2,
    }
    assert counts["corrections_since_bulk"] == len(bulk_state.corrections(db, a))
    assert run_id


def test_threshold_change_recomputes_not_stale(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.6, 0.4])
    _human(db, a, highlights[1], True, minutes_ago=10)  # agrees at 0.3, overturns at 0.5
    s = _state(db, db_c, a)
    assert s["state"] == "done"
    assert s["totals"]["above"] == 1
    assert s["corrections"]["count"] == 1
    edit_code(db, a, CodeEdit(threshold=0.3))
    s = _state(db, db_c, a)
    assert s["state"] == "done"
    assert s["totals"]["above"] == 2
    assert s["corrections"]["count"] == 0
    assert bulk_state.review_counts(db, db_c, a)["human_applied"] == 1


def test_correction_from_other_code_view(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.9])
    judgments.judge(db, a, [highlights[0][0]], applied=False)
    s = _state(db, db_c, a)["corrections"]
    assert s == {"count": 1, "highlight_ids": [highlights[0][0]], "warn": False}


def test_correction_missed_highlight(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.1, 0.1])
    judgments.judge(db, a, [highlights[1][0]], applied=True)
    assert bulk_state.corrections(db, a) == [highlights[1][0]]


def test_agreeing_verdict_is_not_a_correction(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.1, 0.9])
    judgments.judge(db, a, [highlights[0][0]], applied=True)
    judgments.judge(db, a, [highlights[1][0]], applied=False)
    # Before the run finished: not counted, though it disagrees.
    _human(db, a, highlights[2], False, minutes_ago=70)
    assert bulk_state.corrections(db, a) == []


def test_corrections_need_a_done_current_run(db, db_c, codes, highlights):  # noqa: F811
    a, b = codes["A"], codes["B"]
    assert bulk_state.corrections(db, a) == []
    _bulk_with(db, b, highlights, [0.9], status="cancelled", total=5, answered=1)
    judgments.judge(db, b, [highlights[0][0]], applied=False)
    assert bulk_state.corrections(db, b) == []


def test_correction_compares_ai_row_before_the_verdict(db, db_c, codes, highlights, facilitator):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.9])
    _human(db, a, highlights[0], False, minutes_ago=10)
    # A later AI row agreeing with the verdict doesn't undo the correction.
    _ai(db, a, highlights[0], 0.1, None, minutes_ago=5)
    judgments.judge(db, a, [highlights[1][0]], applied=False)
    facilitator([highlights[1][0]])
    assert bulk_state.corrections(db, a) == [highlights[0][0]]


def test_flag_dismissed_resets_count(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.9])
    _human(db, a, highlights[0], False, minutes_ago=10)
    assert len(bulk_state.corrections(db, a)) == 1
    db.add(CodeCompletion(code_id=a, action="flag_dismissed", created_by=101, created_at=_ago(5)))
    db.commit()
    assert bulk_state.corrections(db, a) == []
    judgments.judge(db, a, [highlights[1][0]], applied=False)
    assert bulk_state.corrections(db, a) == [highlights[1][0]]


def test_completed_row_resets_count(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9])
    _human(db, a, highlights[0], False, minutes_ago=10)
    db.add(CodeCompletion(code_id=a, action="completed", created_by=101, created_at=_ago(5)))
    db.commit()
    s = _state(db, db_c, a)
    assert s["corrections"]["count"] == 0
    assert s["complete"] is True


def test_warn_at_config(db, db_c, codes, highlights, monkeypatch):  # noqa: F811
    a = codes["A"]
    monkeypatch.setattr(get_config().bulk, "correction_warn_at", 2)
    _bulk_with(db, a, highlights, [0.9, 0.9])
    judgments.judge(db, a, [highlights[0][0]], applied=False)
    assert _state(db, db_c, a)["corrections"]["warn"] is False
    judgments.judge(db, a, [highlights[1][0]], applied=False)
    assert _state(db, db_c, a)["corrections"]["warn"] is True
    entry = bulk_state.overview(db, db_c)[str(a)]
    assert {k: entry[k] for k in ("state", "unlocked", "corrections", "warn", "complete", "totals")} == {
        "state": "done", "unlocked": False, "corrections": 2, "warn": True, "complete": False,
        "totals": {"above": 2, "below": 0, "unanswered": 0},
    }


def test_overview_matches_state(db, db_c, codes, highlights, client, unlocked):  # noqa: F811
    a, b, c, r = codes["A"], codes["B"], codes["C"], codes["R"]
    _bulk_with(db, a, highlights, [0.9])
    _human(db, a, highlights[0], False, minutes_ago=10)
    _run(db, b, status="cancelled", total=5, answered=2)
    body = client.get("/bulk/overview").json()
    assert str(r) not in body
    for code_id in (a, b, c):
        s = _state(db, db_c, code_id)
        expected = {
            "state": s["state"], "unlocked": s["state"] in ("ready", "stale") and s["unlock"]["unlocked"],
            "corrections": s["corrections"]["count"],
            "warn": s["corrections"]["warn"], "complete": s["complete"],
            "totals": s["totals"] if s["state"] != "stale" else None,
            "unlock": {k: s["unlock"][k] for k in ("judged_since_refinement", "needed", "streak", "streak_needed")},
            "agreement": {k: s["unlock"]["agreement"][k] for k in ("n", "percent_match")},
            "agreement_current": judgments.agreement_current(db, code_id),
            "tags": s["review_counts"]["human_applied"] + s["review_counts"]["ai_applied"],
            "corpus_total": sum(v for k, v in s["review_counts"].items() if k != "corrections_since_bulk"),
            "has_sample": code_id in judgments.current_samples(db),
        }
        assert body[str(code_id)] == expected
    assert body[str(a)]["corrections"] == 1
    assert body[str(c)]["state"] == "ready"


def test_review_found_excludes_bulk_only_highlights(client, db, codes, highlights):  # noqa: F811
    a = codes["A"]
    run_id = _run(db, a)
    _ai(db, a, highlights[0], 0.9, run_id)  # bulk only: left out
    _ai(db, a, highlights[1], 0.9, run_id)
    judgments.judge(db, a, [highlights[1][0]], applied=True)  # bulk plus a verdict: kept
    _ai(db, a, highlights[2], 0.9, None)  # an accepted proposal's row: kept
    _ai(db, a, highlights[3], 0.9, run_id)
    _ai(db, a, highlights[3], 0.2, _run(db, a, kind="find_more"))
    _ai(db, a, highlights[3], 0.9, run_id, minutes_ago=80)  # also a non-bulk row: kept
    found = [r["highlight_id"] for r in client.get(f"/codes/{a}/review").json()["found"]]
    assert highlights[0][0] not in found
    assert {highlights[1][0], highlights[2][0], highlights[3][0]} <= set(found)


def test_bulk_highlights_paged(client, db, codes, highlights, monkeypatch, facilitator):  # noqa: F811
    a = codes["A"]
    monkeypatch.setattr(get_config().bulk, "page_size", 2)
    _bulk_with(db, a, highlights, [0.7, 0.9, 0.7, 0.8, 0.2, 0.95, 0.99])
    judgments.judge(db, a, [highlights[5][0]], applied=True)  # has a verdict: left out
    facilitator([highlights[6][0]])
    ids = [h for h, _ in highlights]
    first = client.get(f"/codes/{a}/bulk/highlights?page=0").json()
    assert (first["total"], first["page"], first["page_size"]) == (4, 0, 2)
    assert [r["highlight_id"] for r in first["rows"]] == [ids[1], ids[3]]
    second = client.get(f"/codes/{a}/bulk/highlights", params={"page": 1}).json()
    assert [r["highlight_id"] for r in second["rows"]] == [ids[0], ids[2]]
    row = first["rows"][0]
    assert row["ai_probability"] == 0.9 and row["human"] is None and row["final"] is True
    assert row["source"] == "bulk"
    # The same shape as review() rows.
    judgments.judge(db, a, [ids[9]], applied=True)
    review_row = client.get(f"/codes/{a}/review").json()["found"][0]
    assert set(row) == set(review_row)
    assert client.get(f"/codes/{a}/bulk/highlights?page=5").json()["rows"] == []


def test_routes_404_and_state(client, db, codes, highlights):  # noqa: F811
    assert client.get("/codes/999999/bulk").status_code == 404
    assert client.get("/codes/999999/bulk/highlights").status_code == 404
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9])
    body = client.get(f"/codes/{a}/bulk").json()
    assert body["state"] == "done"
    assert body["review_counts"]["ai_applied"] == 1


def test_bulk_corrections_route(client, db, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.9])
    judgments.judge(db, a, [highlights[0][0]], applied=False)
    rows = client.get(f"/codes/{a}/bulk/corrections").json()["rows"]
    assert [r["highlight_id"] for r in rows] == [highlights[0][0]]
    assert rows[0]["human"] == "not_applied"
    # A correction judged later comes first, though its highlight id is higher.
    judgments.judge(db, a, [highlights[1][0]], applied=False)
    rows = client.get(f"/codes/{a}/bulk/corrections").json()["rows"]
    assert [r["highlight_id"] for r in rows] == [highlights[1][0], highlights[0][0]]
    assert client.post(f"/codes/{a}/flag/dismiss").status_code == 200
    assert client.get(f"/codes/{a}/bulk/corrections").json() == {"rows": []}
    assert client.get("/codes/999999/bulk/corrections").status_code == 404


def test_corrections_ignoring_dismissal(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.9])
    _human(db, a, highlights[0], False, minutes_ago=10)
    _human(db, a, highlights[1], False, minutes_ago=8)
    completion.dismiss_flag(db, a)
    db.expire_all()
    assert bulk_state.corrections(db, a) == []
    assert bulk_state.corrections(db, a, ignore_dismissed=True) == sorted([highlights[0][0], highlights[1][0]])


def test_overview_unlock_and_agreement(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    entry = bulk_state.overview(db, db_c)[str(a)]
    assert entry["agreement"] == {"n": 0, "percent_match": None}
    for i, h in enumerate(highlights[:4]):
        _ai(db, a, h, 0.9, None)
        _human(db, a, h, True, minutes_ago=10 - i)
    db.expire_all()
    entry = bulk_state.overview(db, db_c)[str(a)]
    assert entry["unlock"] == {
        "judged_since_refinement": 0, "needed": get_config().bulk.judgments_after_refinement,
        "streak": 4, "streak_needed": get_config().bulk.clean_streak,
    }
    assert entry["agreement"] == {"n": 4, "percent_match": 1.0}


def test_overview_tags_count(db, db_c, codes, highlights, facilitator):  # noqa: F811
    a = codes["A"]
    _human(db, a, highlights[0], True, minutes_ago=10)
    _ai(db, a, highlights[1], 0.9, None)
    _ai(db, a, highlights[2], 0.2, None)
    _human(db, a, highlights[3], True, minutes_ago=10)
    facilitator([highlights[3][0]])
    db.expire_all()
    entry = bulk_state.overview(db, db_c)[str(a)]
    assert entry["tags"] == 2
    assert entry["corpus_total"] == CORPUS - 1
    assert entry["has_sample"] is False


def test_overview_has_sample(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    run = SearchRun(
        scope_code_id=None, status="done", started_at=_ago(120), finished_at=_ago(60),
        summary={"kind": "sample", "codes": {str(a): {"tries": 1, "positives": 1}}},
    )
    db.add(run)
    db.commit()
    entries = bulk_state.overview(db, db_c)
    assert entries[str(a)]["has_sample"] is True
    assert entries[str(codes["B"])]["has_sample"] is False


def test_overview_warns_at_five(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    assert get_config().bulk.correction_warn_at == 5
    _bulk_with(db, a, highlights, [0.9] * 5)
    judgments.judge(db, a, [h for h, _ in highlights[:4]], applied=False)
    db.expire_all()
    assert bulk_state.overview(db, db_c)[str(a)]["warn"] is False
    judgments.judge(db, a, [highlights[4][0]], applied=False)
    db.expire_all()
    entry = bulk_state.overview(db, db_c)[str(a)]
    assert (entry["corrections"], entry["warn"]) == (5, True)


# Spot-check by score band


def _band_ids(picked: dict) -> dict[float, set[int]]:
    return {b["center"]: {r["highlight_id"] for r in b["rows"]} for b in picked["bands"]}


def _set_threshold(db, code_id: int, threshold: float) -> None:
    db.get(Code, code_id).threshold = threshold
    db.commit()


def test_bands_draw_by_score(client, db, db_c, codes, highlights, monkeypatch):  # noqa: F811
    a = codes["A"]
    ps = [0.90, 0.92, 0.93, 0.95, 0.97, 0.99, 1.0, 0.89, 0.85, 0.80]
    _bulk_with(db, a, highlights, ps, total=10, answered=10)
    hid = [h for h, _ in highlights]
    picked = bulk_state.spot_check(db, db_c, a, random.Random(1))
    assert [b["center"] for b in picked["bands"]] == [0.95, 0.85, 0.75, 0.65, 0.55]
    top = picked["bands"][0]["rows"]
    assert len(top) == 5 and {r["highlight_id"] for r in top} <= set(hid[:7])
    assert all(0.90 <= r["ai_probability"] <= 1.0 for r in top)
    assert {"highlight_id", "text", "ai_probability", "human"} <= set(top[0])
    assert _band_ids(picked)[0.85] == set(hid[7:10])
    # The top band includes 1.0; a larger size takes every candidate.
    monkeypatch.setattr(get_config().bulk, "spot_check_per_band", 10)
    assert _band_ids(bulk_state.spot_check(db, db_c, a, random.Random(1)))[0.95] == set(hid[:7])
    # The route, and an unknown code.
    res = client.get(f"/codes/{a}/bulk/spot_check")
    assert res.status_code == 200
    assert _band_ids(res.json())[0.95] == set(hid[:7])
    assert client.get("/codes/999999/bulk/spot_check").status_code == 404


def test_bands_under_threshold_omitted(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _set_threshold(db, a, 0.7)
    ps = [0.78, 0.72, 0.70, 0.69, 0.66, 0.60, 0.56]
    _bulk_with(db, a, highlights, ps, total=7, answered=7)
    hid = [h for h, _ in highlights]
    picked = bulk_state.spot_check(db, db_c, a, random.Random(0))
    assert [b["center"] for b in picked["bands"]] == [0.95, 0.85, 0.75]
    assert _band_ids(picked)[0.75] == set(hid[:3])


def test_empty_band_returned_empty(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.95, 0.75, 0.3], total=3, answered=3)
    picked = bulk_state.spot_check(db, db_c, a, random.Random(0))
    bands = {b["center"]: b["rows"] for b in picked["bands"]}
    assert bands[0.85] == [] and bands[0.65] == [] and bands[0.55] == []
    assert len(bands[0.95]) == 1 and len(bands[0.75]) == 1


def test_below_threshold_group(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    ps = [0.9, 0.6, 0.49, 0.45, 0.3, 0.2, 0.1, 0.05, 0.0]
    _bulk_with(db, a, highlights, ps, total=9, answered=9)
    hid = [h for h, _ in highlights]
    below = bulk_state.spot_check(db, db_c, a, random.Random(0))["below_threshold"]
    assert len(below) == 5 and {r["highlight_id"] for r in below} <= set(hid[2:9])
    assert all(r["ai_probability"] < 0.5 for r in below)


def test_same_seed_same_draw(client, db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    ps = [0.91 + 0.004 * i for i in range(10)] + [0.1 + 0.03 * i for i in range(10)]
    run_id = _bulk_with(db, a, highlights, ps, total=20, answered=20)

    def ids(picked: dict) -> list[int]:
        rows = [r for b in picked["bands"] for r in b["rows"]] + picked["below_threshold"]
        return [r["highlight_id"] for r in rows]

    first = ids(bulk_state.spot_check(db, db_c, a, random.Random(run_id)))
    assert len(first) == 10
    assert first == ids(bulk_state.spot_check(db, db_c, a, random.Random(run_id)))
    assert ids(client.get(f"/codes/{a}/bulk/spot_check").json()) == first
    assert ids(client.get(f"/codes/{a}/bulk/spot_check").json()) == first


def test_judged_and_facilitator_left_out(db, db_c, codes, highlights, facilitator):  # noqa: F811
    a, b = codes["A"], codes["B"]
    # The run finished 60 minutes ago.
    _bulk_with(db, a, highlights, [0.95, 0.95, 0.95, 0.95, 0.4, 0.4], total=6, answered=6)
    # Judged before the run first finished: left out.
    _human(db, a, highlights[0], True, minutes_ago=70)
    _human(db, a, highlights[4], False, minutes_ago=70)
    # Judged after it: kept, showing its verdict.
    _human(db, a, highlights[3], True, minutes_ago=10)
    facilitator([highlights[1][0]])
    # Another code's AI row, and a non-bulk AI row for A, are not spot-check candidates.
    _ai(db, b, highlights[8], 0.95, None)
    _ai(db, a, highlights[9], 0.95, None)
    picked = bulk_state.spot_check(db, db_c, a, random.Random(0))
    assert _band_ids(picked)[0.95] == {highlights[2][0], highlights[3][0]}
    judged = next(r for r in picked["bands"][0]["rows"] if r["highlight_id"] == highlights[3][0])
    assert judged["human"] == "applied"
    assert {r["highlight_id"] for r in picked["below_threshold"]} == {highlights[5][0]}
    # With no current bulk run there is nothing to check.
    empty = bulk_state.spot_check(db, db_c, b, random.Random(0))
    assert all(band["rows"] == [] for band in empty["bands"]) and empty["below_threshold"] == []


def test_judged_before_first_finish_uses_first_finished_at(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    run_id = _bulk_with(db, a, highlights, [0.95, 0.95], total=2, answered=2)
    # A gap resume moved finished_at to 60 minutes ago; the run first finished 100 minutes ago.
    run = db.get(SearchRun, run_id)
    run.summary = {**run.summary, "first_finished_at": _ago(100).replace(tzinfo=None).isoformat()}
    db.commit()
    _human(db, a, highlights[0], True, minutes_ago=80)
    picked = bulk_state.spot_check(db, db_c, a, random.Random(0))
    assert _band_ids(picked)[0.95] == {highlights[0][0], highlights[1][0]}


def test_draw_stable_after_verdict(client, db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    ps = [0.91 + 0.004 * i for i in range(10)] + [0.1 + 0.03 * i for i in range(10)]
    run_id = _bulk_with(db, a, highlights, ps, total=20, answered=20)

    def ids(picked: dict) -> list[int]:
        rows = [r for b in picked["bands"] for r in b["rows"]] + picked["below_threshold"]
        return [r["highlight_id"] for r in rows]

    first = bulk_state.spot_check(db, db_c, a, random.Random(run_id))
    shown = first["bands"][0]["rows"][0]["highlight_id"]
    judgments.judge(db, a, [shown], False, db_c)
    db.expire_all()
    again = bulk_state.spot_check(db, db_c, a, random.Random(run_id))
    assert ids(again) == ids(first)
    row = next(r for r in again["bands"][0]["rows"] if r["highlight_id"] == shown)
    assert row["human"] == "not_applied"
    assert ids(client.get(f"/codes/{a}/bulk/spot_check").json()) == ids(first)


def _finished_with_correction(db, code_id: int, highlights, verdict_ago: int = 10) -> None:
    """A done bulk run calling two highlights yes, marked complete, then one overturned."""
    _bulk_with(db, code_id, highlights, [0.9, 0.9])
    db.add(CodeCompletion(code_id=code_id, action="completed", created_by=101, created_at=_ago(30)))
    db.commit()
    _human(db, code_id, highlights[0], False, minutes_ago=verdict_ago)


def _all_corrections(db, db_c) -> list[dict]:
    db.expire_all()
    return bulk_state.all_corrections(db, db_c)


def test_all_corrections_lists_complete_codes_only(client, db, db_c, codes, highlights):  # noqa: F811
    a, b, c = codes["A"], codes["B"], codes["C"]
    # C is complete with a correction, A too; B has a correction but is not complete.
    _finished_with_correction(db, c, highlights)
    _finished_with_correction(db, a, highlights)
    _bulk_with(db, b, highlights, [0.9])
    _human(db, b, highlights[0], False, minutes_ago=10)
    db.expire_all()
    assert len(bulk_state.corrections(db, b)) == 1
    entries = _all_corrections(db, db_c)
    assert [(e["code_id"], e["name"]) for e in entries] == [(a, "A"), (c, "C")]
    assert entries[0]["rows"] == bulk_state.bulk_corrections(db, db_c, a)["rows"]
    assert [r["highlight_id"] for r in entries[0]["rows"]] == [highlights[0][0]]
    assert client.get("/bulk/corrections").json() == {"codes": entries}
    # A complete code with no corrections is left out; so is a reopened one.
    completion.reopen(db, c)
    assert [e["code_id"] for e in _all_corrections(db, db_c)] == [a]


def test_all_corrections_respects_dismissal(client, db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _finished_with_correction(db, a, highlights)
    assert [e["code_id"] for e in _all_corrections(db, db_c)] == [a]
    assert client.post(f"/codes/{a}/flag/dismiss").status_code == 200
    assert _all_corrections(db, db_c) == []
    assert client.get("/bulk/corrections").json() == {"codes": []}
    # A verdict after the dismissal is a correction again, and matches the overview's count.
    judgments.judge(db, a, [highlights[1][0]], applied=False)
    entries = _all_corrections(db, db_c)
    assert [r["highlight_id"] for r in entries[0]["rows"]] == [highlights[1][0]]
    assert bulk_state.overview(db, db_c)[str(a)]["corrections"] == len(entries[0]["rows"])
