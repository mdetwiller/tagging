from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_config
from ..models import Code, CodeRevision, CodeRules, Coding, DriftProposal
from . import marks
from .codebook_edit import CodeNotFound
from .judgments import agreement_stats, latest_by_pair

BOUNDARY_FIELDS = ("name", "definition")
REFINING_PROPOSAL_STATUSES = ("accepted", "dismissed", "rolled_back")


def _newest(*times: datetime | None) -> datetime | None:
    present = [t for t in times if t is not None]
    return max(present) if present else None


def _last_boundary_revision_at(db: Session, code_id: int) -> datetime | None:
    return db.scalar(
        select(func.max(CodeRevision.created_at)).where(
            CodeRevision.code_id == code_id, CodeRevision.field.in_(BOUNDARY_FIELDS)
        )
    )


def last_refinement_at(db: Session, code_id: int) -> datetime | None:
    """The newest name or definition revision, rules row the researcher wrote (source "user"),
    or decision (accept, dismiss, rollback) on a drift proposal. A no_change answer, a threshold
    edit and a rules row written by a proposal or rollback are not refinements on their own."""
    decided = db.scalar(
        select(func.max(DriftProposal.decided_at)).where(
            DriftProposal.code_id == code_id, DriftProposal.status.in_(REFINING_PROPOSAL_STATUSES)
        )
    )
    user_rules = db.scalar(
        select(func.max(CodeRules.created_at)).where(CodeRules.code_id == code_id, CodeRules.source == "user")
    )
    return _newest(_last_boundary_revision_at(db, code_id), decided, user_rules)


def _last_change(db: Session, code_id: int) -> tuple[datetime | None, str | None]:
    """(when, which table: "revision" or "rules") of the newest name or definition revision,
    or rules row; (None, None) without one."""
    revision = _last_boundary_revision_at(db, code_id)
    rules = db.scalar(select(func.max(CodeRules.created_at)).where(CodeRules.code_id == code_id))
    if rules is not None and (revision is None or rules > revision):
        return rules, "rules"
    return revision, "revision" if revision is not None else None


def last_change_at(db: Session, code_id: int) -> datetime | None:
    """The newest name or definition revision, or rules row. A threshold edit is not a change."""
    return _last_change(db, code_id)[0]


def _judged(db: Session, code_id: int) -> list[tuple[int, bool, datetime]]:
    """(highlight_id, human yes, when) at each highlight's newest human row for the code,
    newest row first, leaving out facilitator turns."""
    newest: dict[int, tuple[int, bool, datetime]] = {}
    rows = db.execute(
        select(Coding.id, Coding.highlight_id, Coding.status, Coding.created_at).where(
            Coding.code_id == code_id, Coding.is_ai_generated.is_(False)
        )
    )
    for row_id, hid, status, created_at in rows:
        if hid not in newest or row_id > newest[hid][0]:
            newest[hid] = (row_id, status == "applied", created_at)
    facilitator = marks.facilitator_ids(db)
    ordered = sorted(
        ((row_id, hid, yes, at) for hid, (row_id, yes, at) in newest.items() if hid not in facilitator),
        reverse=True,
    )
    return [(hid, yes, at) for _, hid, yes, at in ordered]


def unlock_status(db: Session, code_id: int) -> dict:
    """Whether bulk tagging is unlocked for the code, by either path: enough distinct highlights
    judged after the newer of the latest refinement and the latest change, or a clean streak of verdicts matching the AI's call at
    the threshold since the latest change. Agreement is over the post-refinement judgments (the
    streak window when there has been no refinement) and only ever warns."""
    code = db.get(Code, code_id)
    if code is None:
        raise CodeNotFound(code_id)
    bulk = get_config().bulk
    judged = _judged(db, code_id)
    ai = latest_by_pair(db, [code_id], [hid for hid, _, _ in judged]) if judged else {}

    def ai_probability(hid: int) -> float | None:
        latest = ai.get((code_id, hid))
        return None if latest is None else latest.ai_probability

    def ai_yes(hid: int) -> bool | None:
        p = ai_probability(hid)
        return None if p is None else p >= code.threshold

    refined_at = last_refinement_at(db, code_id)
    changed_at, change_kind = _last_change(db, code_id)
    # A change that is not a refinement (a version restore's rules row) still restarts the count.
    refinement_window = _newest(refined_at, changed_at) if refined_at is not None else None
    since_refinement = [j for j in judged if j[2] > refinement_window] if refinement_window is not None else []
    since_change = [j for j in judged if j[2] > changed_at] if changed_at is not None else judged

    streak = 0
    streak_breaker = None
    for hid, human, _ in since_change:
        call = ai_yes(hid)
        if call is None:
            continue
        if call != human:
            streak_breaker = {"highlight_id": hid, "human": human, "ai_probability": ai_probability(hid)}
            break
        streak += 1

    window = since_refinement if refined_at is not None else since_change
    calls = ((human, ai_yes(hid)) for hid, human, _ in window)
    agreement = agreement_stats((human, call) for human, call in calls if call is not None)

    if len(since_refinement) >= bulk.judgments_after_refinement:
        path = "refinement"
    elif streak >= bulk.clean_streak:
        path = "clean_streak"
    else:
        path = None
    return {
        "unlocked": path is not None,
        "path": path,
        "judged_since_refinement": len(since_refinement),
        "needed": bulk.judgments_after_refinement,
        "streak": streak,
        "streak_needed": bulk.clean_streak,
        "streak_breaker": streak_breaker,
        "refined_at": refined_at.isoformat() if refined_at else None,
        "agreement": agreement,
        "agreement_warning": agreement["n"] > 0 and agreement["percent_match"] < bulk.agreement_warn_below,
        "changed_at": changed_at.isoformat() if changed_at else None,
        "change_kind": change_kind,
    }
