from __future__ import annotations

import random

import pytest
from sqlalchemy import func, select

from app.config import get_config
from app.models import CodeCompletion
from app.schemas import CodeEdit
from app.services import bulk_state, completion, rules, search_run, versions
from app.services.codebook_edit import edit_code
from tests.test_bulk_state import (  # noqa: F401
    _ai,
    _bulk_with,
    _human,
    _run,
    client,
    db,
    db_c,
    facilitator,
    highlights,
    small_corpus,
)
from tests.test_judgments import codes  # noqa: F401
from tests.test_search_run import FakeJev, _ranker, concurrency, sample_size, sessions  # noqa: F401
from tests.test_search_run import _run as _search


def _complete_row(db, code_id: int) -> None:
    """Marks the code complete directly, for hooks that only check is_complete."""
    db.add(CodeCompletion(code_id=code_id, action="completed", created_by=get_config().user_id))
    db.commit()


def _actions(db, code_id: int) -> list[str]:
    db.expire_all()
    return list(
        db.scalars(select(CodeCompletion.action).where(CodeCompletion.code_id == code_id).order_by(CodeCompletion.id))
    )


def _count(db) -> int:
    return db.scalar(select(func.count(CodeCompletion.id)))


# Mark complete


def test_mark_complete_requires_done_bulk_run(db, db_c, codes, highlights):  # noqa: F811
    a, b = codes["A"], codes["B"]
    with pytest.raises(completion.CompletionConflict):
        completion.mark_complete(db, db_c, a, None, [])
    _bulk_with(db, b, highlights, [0.9, 0.1], status="running")
    with pytest.raises(completion.CompletionConflict):
        completion.mark_complete(db, db_c, b, None, [])
    _bulk_with(db, codes["C"], highlights, [0.9], status="cancelled", total=5, answered=1)
    with pytest.raises(completion.CompletionConflict):
        completion.mark_complete(db, db_c, codes["C"], None, [])
    assert _actions(db, a) == [] and _actions(db, b) == []
    assert completion.is_complete(db, a) is False


def test_mark_complete_records_spot_check(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    run_id = _bulk_with(db, a, highlights, [0.9, 0.9, 0.2, 0.2], total=4, answered=4)
    _human(db, a, highlights[0], True, minutes_ago=10)  # agrees
    _human(db, a, highlights[1], False, minutes_ago=10)  # disagrees
    _human(db, a, highlights[2], False, minutes_ago=10)  # agrees
    # A later non-bulk call doesn't change what the bulk run said.
    _ai(db, a, highlights[2], 0.9, None, minutes_ago=5)
    ids = [h for h, _ in highlights[:4]]
    row = completion.mark_complete(db, db_c, a, "Looks right.", ids)
    assert row.action == "completed"
    assert row.note == "Looks right."
    assert row.bulk_run_id == run_id
    assert row.created_by == get_config().user_id
    assert row.spot_check == {"shown": 4, "judged": 3, "agreed": 2, "unanswered": 0}
    assert completion.is_complete(db, a) is True
    assert completion.complete_code_ids(db) >= {a}
    assert bulk_state.state(db, db_c, a)["complete"] is True
    assert bulk_state.overview(db, db_c)[str(a)]["complete"] is True


def test_mark_complete_without_spot_check(db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.1], total=2, answered=2)
    row = completion.mark_complete(db, db_c, a, None, [])
    assert row.spot_check == {"unanswered": 0} and row.note is None
    assert completion.is_complete(db, a) is True
    with pytest.raises(completion.CompletionConflict):
        completion.mark_complete(db, db_c, a, None, [])


def test_mark_complete_routes(client, db, codes, highlights):  # noqa: F811
    a = codes["A"]
    assert client.post(f"/codes/{a}/complete", json={}).status_code == 409
    assert client.post("/codes/999999/complete", json={}).status_code == 404
    run_id = _bulk_with(db, a, highlights, [0.9, 0.1], total=2, answered=2)
    res = client.post(f"/codes/{a}/complete", json={"note": "ok", "spot_check_ids": [highlights[0][0]]})
    assert res.status_code == 200
    body = res.json()
    assert body["action"] == "completed" and body["note"] == "ok" and body["bulk_run_id"] == run_id
    assert body["spot_check"] == {"shown": 1, "judged": 0, "agreed": 0, "unanswered": 0}


def test_mark_complete_allowed_with_gaps_records_unanswered(db, db_c, codes, highlights):  # noqa: F811
    a, b = codes["A"], codes["B"]
    _bulk_with(db, a, highlights, [0.9], total=5, answered=1)
    row = completion.mark_complete(db, db_c, a, None, [])
    assert row.spot_check == {"unanswered": 4}
    _bulk_with(db, b, highlights, [0.9, 0.2], total=3, answered=2)
    row = completion.mark_complete(db, db_c, b, None, [highlights[0][0]])
    assert row.spot_check == {"shown": 1, "judged": 0, "agreed": 0, "unanswered": 1}


# Reopen


def test_reopen_writes_row(client, db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    with pytest.raises(completion.CompletionConflict):
        completion.reopen(db, a)
    assert client.post(f"/codes/{a}/reopen").status_code == 409
    assert client.post("/codes/999999/reopen").status_code == 404
    _complete_row(db, a)
    res = client.post(f"/codes/{a}/reopen")
    assert res.status_code == 200 and res.json()["action"] == "reopened"
    assert _actions(db, a) == ["completed", "reopened"]
    assert completion.is_complete(db, a) is False


def test_definition_edit_reopens(db, codes):  # noqa: F811
    a, b = codes["A"], codes["B"]
    _complete_row(db, a)
    edit_code(db, a, CodeEdit(definition="A sharper definition."))
    assert _actions(db, a) == ["completed", "reopened"]
    # A code that isn't complete gets no row.
    edit_code(db, b, CodeEdit(name="B renamed"))
    assert _actions(db, b) == []
    # Setting the same name again changes nothing, so it doesn't reopen.
    _complete_row(db, a)
    edit_code(db, a, CodeEdit(name="A"))
    assert _actions(db, a) == ["completed", "reopened", "completed"]


def test_threshold_edit_does_not_reopen(db, codes):  # noqa: F811
    a = codes["A"]
    _complete_row(db, a)
    edit_code(db, a, CodeEdit(threshold=0.7, status="ACTIVE", parent_code_id=None))
    assert _actions(db, a) == ["completed"]
    assert completion.is_complete(db, a) is True


def test_proposal_rules_change_reopens(db, codes):  # noqa: F811
    a = codes["A"]
    _complete_row(db, a)
    rules.set_rules(db, a, ["Must mention cost."], [], source="proposal")
    assert _actions(db, a) == ["completed", "reopened"]
    rules.set_rules(db, a, ["Must mention price."], [], source="user")
    assert _actions(db, a) == ["completed", "reopened"]


def test_version_restore_reopens(db, codes):  # noqa: F811
    a, b, c = codes["A"], codes["B"], codes["C"]
    version = versions.save_version(db, "Before changes")
    edit_code(db, a, CodeEdit(definition="Changed.", threshold=0.6))
    rules.set_rules(db, a, ["x"], [], source="user")
    rules.set_rules(db, b, ["y"], [], source="user")
    edit_code(db, c, CodeEdit(threshold=0.8))
    for code_id in (a, b, c):
        _complete_row(db, code_id)
    versions.restore(db, version.id)
    # One row per restored code whose name, definition or rules changed; a threshold-only
    # restore leaves the code complete.
    assert _actions(db, a) == ["completed", "reopened"]
    assert _actions(db, b) == ["completed", "reopened"]
    assert _actions(db, c) == ["completed"]


# Flag dismissal


def test_flag_dismiss(client, db, db_c, codes, highlights):  # noqa: F811
    a = codes["A"]
    assert client.post(f"/codes/{a}/flag/dismiss").status_code == 409
    assert client.post("/codes/999999/flag/dismiss").status_code == 404
    run_id = _bulk_with(db, a, highlights, [0.9, 0.1], total=2, answered=2)
    completion.mark_complete(db, db_c, a, None, [])
    res = client.post(f"/codes/{a}/flag/dismiss")
    assert res.status_code == 200
    assert res.json()["action"] == "flag_dismissed" and res.json()["bulk_run_id"] == run_id
    # A dismissed flag doesn't change whether the code is complete.
    assert completion.is_complete(db, a) is True
    assert completion.reopen(db, a).action == "reopened"
    completion.dismiss_flag(db, a)
    assert completion.is_complete(db, a) is False


def test_rows_never_deleted(client, db, codes, highlights):  # noqa: F811
    a = codes["A"]
    _bulk_with(db, a, highlights, [0.9, 0.1], total=2, answered=2)
    counts = [_count(db)]
    seen: list[int] = []
    for path in ("complete", "flag/dismiss", "reopen", "complete", "reopen"):
        res = client.post(f"/codes/{a}/{path}", json={} if path == "complete" else None)
        assert res.status_code == 200, res.text
        seen.append(res.json()["id"])
        db.expire_all()
        counts.append(_count(db))
        assert set(seen) <= set(db.scalars(select(CodeCompletion.id)))
    assert counts == sorted(counts) and counts[-1] == counts[0] + 5


# Spot-check


def _ids(rows: list[dict]) -> set[int]:
    return {r["highlight_id"] for r in rows}


def test_spot_check_band_and_sizes(client, db, db_c, codes, highlights, monkeypatch):  # noqa: F811
    a = codes["A"]
    cfg = get_config().bulk
    monkeypatch.setattr(cfg, "spot_check_above", 3)
    monkeypatch.setattr(cfg, "spot_check_below", 2)
    monkeypatch.setattr(cfg, "spot_check_band", 0.15)
    ps = [0.9, 0.8, 0.7, 0.6, 0.5, 0.45, 0.4, 0.36, 0.3, 0.1]
    _bulk_with(db, a, highlights, ps, total=10, answered=10)
    hid = [h for h, _ in highlights]
    above, band = set(hid[:5]), set(hid[5:8])
    picked = bulk_state.spot_check(db, db_c, a, random.Random(1))
    assert len(picked["above"]) == 3 and _ids(picked["above"]) <= above
    assert len(picked["below"]) == 2 and _ids(picked["below"]) <= band
    assert picked == bulk_state.spot_check(db, db_c, a, random.Random(1))
    row = picked["above"][0]
    assert {"highlight_id", "text", "ai_probability", "human"} <= set(row)
    # Larger sizes take everything in range.
    monkeypatch.setattr(cfg, "spot_check_above", 10)
    monkeypatch.setattr(cfg, "spot_check_below", 10)
    picked = bulk_state.spot_check(db, db_c, a, random.Random(2))
    assert _ids(picked["above"]) == above and _ids(picked["below"]) == band
    # The route.
    res = client.get(f"/codes/{a}/bulk/spot_check")
    assert res.status_code == 200
    assert _ids(res.json()["above"]) == above and _ids(res.json()["below"]) == band
    assert client.get("/codes/999999/bulk/spot_check").status_code == 404


def test_spot_check_excludes_judged_and_facilitator(db, db_c, codes, highlights, facilitator):  # noqa: F811
    a, b = codes["A"], codes["B"]
    _bulk_with(db, a, highlights, [0.9, 0.9, 0.9, 0.9, 0.4, 0.4], total=6, answered=6)
    _human(db, a, highlights[0], True, minutes_ago=10)
    _human(db, a, highlights[4], False, minutes_ago=10)
    facilitator([highlights[1][0]])
    # Another code's AI row, and a non-bulk AI row for A, are not spot-check candidates.
    _ai(db, b, highlights[8], 0.9, None)
    _ai(db, a, highlights[9], 0.9, None)
    picked = bulk_state.spot_check(db, db_c, a, random.Random(0))
    assert _ids(picked["above"]) == {highlights[2][0], highlights[3][0]}
    assert _ids(picked["below"]) == {highlights[5][0]}
    # With no current bulk run there is nothing to check.
    assert bulk_state.spot_check(db, db_c, b, random.Random(0)) == {"above": [], "below": []}


# Runs leave complete codes out


def test_sample_run_skips_complete_codes(db, codes, sessions, concurrency, sample_size):  # noqa: F811
    a, b, c = codes["A"], codes["B"], codes["C"]
    sample_size(4)
    _complete_row(db, b)
    client = FakeJev(lambda h, code: 0.0)
    run = _search(sessions, None, client, rank=None)
    assert run.status == "done" and client.bodies
    assert all(set(body["questions"]) == {f"c{a}", f"c{c}"} for body in client.bodies)


def test_find_more_skips_other_complete_codes(db, codes, sessions, concurrency, highlights):  # noqa: F811
    a, b, c = codes["A"], codes["B"], codes["C"]
    _complete_row(db, a)
    _complete_row(db, b)
    client = FakeJev(lambda h, code: 0.9)
    run = _search(sessions, a, client, _ranker([h for h, _ in highlights]))
    assert run.status == "done" and client.bodies
    # The scope code is asked even though it is complete; other complete codes are not.
    assert all(set(body["questions"]) == {f"c{a}", f"c{c}"} for body in client.bodies)


def test_sample_run_refused_when_every_active_code_is_complete(client, db, codes):  # noqa: F811
    for name in ("A", "B", "C"):
        _complete_row(db, codes[name])
    res = client.post("/runs", json={})
    assert res.status_code == 409
    assert res.json()["detail"] == "every active code is complete"
    # Reopening one code lets a sample run start again (checked without starting it).
    completion.reopen(db, codes["B"])
    search_run._check_can_start(None, db, None)


def test_find_more_not_refused_for_completeness(db, db_c, codes):  # noqa: F811
    # A find-more run always asks its own scope code, so complete codes never leave it empty;
    # it goes on to the embedding checks.
    for name in ("A", "B", "C"):
        _complete_row(db, codes[name])
    with pytest.raises(search_run.RunConflict) as exc:
        search_run._check_can_start(db_c, db, codes["A"])
    assert "every active code is complete" not in str(exc.value)
    assert "embed" in str(exc.value).lower()
