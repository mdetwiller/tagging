from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_config
from ..models import ActivityPing, CodeCompletion, Coding, FamilyNote, SearchRun
from . import completion
from .embeddings import current_active_codes


def record_ping(db: Session, active_seconds: int) -> ActivityPing:
    seconds = max(1, min(int(active_seconds), get_config().activity.max_ping_seconds))
    row = ActivityPing(active_seconds=seconds, created_by=get_config().user_id)
    db.add(row)
    db.commit()
    return row


def group_sessions(pings: list[tuple[datetime, int]], gap: timedelta) -> list[dict]:
    """Pings no more than `gap` apart form one session, oldest first. A session starts its first
    ping's active seconds before that ping, because a ping reports the time that led up to it."""
    sessions: list[dict] = []
    for at, seconds in sorted(pings):
        if sessions and at - sessions[-1]["end"] <= gap:
            sessions[-1]["end"] = at
            sessions[-1]["active_seconds"] += seconds
        else:
            sessions.append({"start": at - timedelta(seconds=seconds), "end": at, "active_seconds": seconds})
    return sessions


def finished_all_at(db: Session) -> datetime | None:
    """When the last of the current codebook's active codes was marked complete, while every one
    of them still is; None otherwise."""
    code_ids = {code.id for code in current_active_codes(db)}
    if not code_ids:
        return None
    newest: dict[int, CodeCompletion] = {}
    for row in db.scalars(
        select(CodeCompletion)
        .where(CodeCompletion.code_id.in_(code_ids), CodeCompletion.action != completion.FLAG_DISMISSED)
        .order_by(CodeCompletion.id)
    ):
        newest[row.code_id] = row
    if set(newest) != code_ids or any(row.action != completion.COMPLETED for row in newest.values()):
        return None
    return max(row.created_at for row in newest.values())


def _current_notes(db: Session) -> int:
    newest: dict[int, str] = {}
    for code_id, text in db.execute(select(FamilyNote.code_id, FamilyNote.text).order_by(FamilyNote.id)):
        newest[code_id] = text
    return sum(1 for text in newest.values() if text.strip())


def workspace_usage(db: Session) -> dict:
    """One workspace's activity and progress, from its own tables."""
    human = Coding.is_ai_generated.is_(False)
    pairs = select(Coding.code_id, Coding.highlight_id).where(human).distinct().subquery()
    code_ids = {code.id for code in current_active_codes(db)}
    pings = [(at, seconds) for at, seconds in db.execute(select(ActivityPing.created_at, ActivityPing.active_seconds))]
    sessions = group_sessions(pings, timedelta(minutes=get_config().activity.session_gap_minutes))
    return {
        "judged": db.scalar(select(func.count()).select_from(pairs)) or 0,
        "verdicts": db.scalar(select(func.count(Coding.id)).where(human)) or 0,
        "last_verdict_at": db.scalar(select(func.max(Coding.created_at)).where(human)),
        "jev_runs": db.scalar(select(func.count(SearchRun.id))) or 0,
        "notes": _current_notes(db),
        "codes": len(code_ids),
        "codes_complete": len(completion.complete_code_ids(db) & code_ids),
        "finished_all_at": finished_all_at(db),
        "active_seconds": sum(s["active_seconds"] for s in sessions),
        "last_seen_at": sessions[-1]["end"] if sessions else None,
        "sessions": sessions,
    }
