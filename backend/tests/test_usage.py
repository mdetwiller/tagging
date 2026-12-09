from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from app.config import get_config
from app.models import ActivityPing, CodeCompletion, Coding
from app.services import usage
from tests.test_judgments import client, codes, db  # noqa: F401

T0 = datetime(2026, 12, 9, 10, 0, 0)


def _completion(db, code_id: int, action: str, at: datetime) -> None:  # noqa: F811
    db.add(CodeCompletion(code_id=code_id, action=action, created_by=get_config().user_id, created_at=at))
    db.commit()


def _verdict(db, code_id: int, highlight_id: int, ai: bool = False) -> None:  # noqa: F811
    db.add(
        Coding(
            code_id=code_id, highlight_id=highlight_id, conversation_id=1, is_ai_generated=ai,
            status="suggested" if ai else "applied", created_by=get_config().user_id,
        )
    )
    db.commit()


def test_group_sessions_splits_at_the_gap_and_sums_active_seconds():
    pings = [
        (T0 + timedelta(minutes=31 + 60), 60),  # out of order on purpose
        (T0, 60),
        (T0 + timedelta(minutes=1), 30),
        (T0 + timedelta(minutes=31), 45),  # exactly 30 minutes after the previous ping: same session
    ]
    sessions = usage.group_sessions(pings, timedelta(minutes=30))
    assert sessions == [
        {"start": T0 - timedelta(seconds=60), "end": T0 + timedelta(minutes=31), "active_seconds": 135},
        {"start": T0 + timedelta(minutes=91) - timedelta(seconds=60), "end": T0 + timedelta(minutes=91), "active_seconds": 60},
    ]
    assert usage.group_sessions([], timedelta(minutes=30)) == []


def test_finished_all_at_needs_every_active_code_complete(db, codes):  # noqa: F811
    a, b, c, retired = codes["A"], codes["B"], codes["C"], codes["R"]
    _completion(db, a, "completed", T0)
    _completion(db, b, "completed", T0 + timedelta(hours=1))
    _completion(db, retired, "completed", T0 + timedelta(hours=9))
    assert usage.finished_all_at(db) is None
    _completion(db, c, "completed", T0 + timedelta(hours=2))
    assert usage.finished_all_at(db) == T0 + timedelta(hours=2)
    # A dismissed correction flag is not a change of state.
    _completion(db, a, "flag_dismissed", T0 + timedelta(hours=3))
    assert usage.finished_all_at(db) == T0 + timedelta(hours=2)
    _completion(db, b, "reopened", T0 + timedelta(hours=4))
    assert usage.finished_all_at(db) is None
    _completion(db, b, "completed", T0 + timedelta(hours=5))
    assert usage.finished_all_at(db) == T0 + timedelta(hours=5)
    report = usage.workspace_usage(db)
    assert (report["codes"], report["codes_complete"], report["finished_all_at"]) == (3, 3, T0 + timedelta(hours=5))


def test_workspace_usage_counts_human_pairs_only(db, codes):  # noqa: F811
    before = usage.workspace_usage(db)
    _verdict(db, codes["A"], 900001)
    _verdict(db, codes["A"], 900001)  # a changed verdict: still one pair
    _verdict(db, codes["B"], 900001)
    _verdict(db, codes["A"], 900002, ai=True)
    after = usage.workspace_usage(db)
    assert after["judged"] - before["judged"] == 2
    assert after["verdicts"] - before["verdicts"] == 3
    assert (after["codes"], after["codes_complete"], after["finished_all_at"]) == (3, 0, None)


def test_post_activity_records_a_capped_ping(client, db):  # noqa: F811
    cap = get_config().activity.max_ping_seconds
    assert client.post("/activity", json={"active_seconds": 45}).json() == {"ok": True}
    assert client.post("/activity", json={"active_seconds": cap + 500}).status_code == 200
    rows = list(db.scalars(select(ActivityPing).order_by(ActivityPing.id.desc()).limit(2)))
    assert [r.active_seconds for r in rows] == [cap, 45]
    assert all(r.created_by == get_config().user_id for r in rows)
    assert client.post("/activity", json={"active_seconds": 0}).status_code == 422
    report = usage.workspace_usage(db)
    assert report["active_seconds"] >= cap + 45
    assert report["last_seen_at"] == rows[0].created_at
