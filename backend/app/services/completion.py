from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_config
from ..models import Code, CodeCompletion, Coding

# Imports only models and config at module level: codebook_edit, rules, versions, search_run
# and bulk_state all import this module.

COMPLETED = "completed"
REOPENED = "reopened"
FLAG_DISMISSED = "flag_dismissed"


class CompletionConflict(RuntimeError):
    """The code is not in a state that allows the action (409)."""


def _check_code(db: Session, code_id: int) -> None:
    from .codebook_edit import CodeNotFound

    if db.get(Code, code_id) is None:
        raise CodeNotFound(code_id)


def is_complete(db: Session, code_id: int) -> bool:
    """The newest completion row that isn't a dismissed flag says "completed"."""
    action = db.scalar(
        select(CodeCompletion.action)
        .where(CodeCompletion.code_id == code_id, CodeCompletion.action != FLAG_DISMISSED)
        .order_by(CodeCompletion.id.desc())
        .limit(1)
    )
    return action == COMPLETED


def complete_code_ids(db: Session) -> set[int]:
    newest: dict[int, str] = {}
    for code_id, action in db.execute(
        select(CodeCompletion.code_id, CodeCompletion.action)
        .where(CodeCompletion.action != FLAG_DISMISSED)
        .order_by(CodeCompletion.id)
    ):
        newest[code_id] = action
    return {code_id for code_id, action in newest.items() if action == COMPLETED}


def _write(db: Session, code_id: int, action: str, **fields) -> CodeCompletion:
    row = CodeCompletion(code_id=code_id, action=action, created_by=get_config().user_id, **fields)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _spot_check(db: Session, code: Code, run_id: int, ids: list[int]) -> dict:
    """`agreed` counts the ids whose newest verdict matches the bulk run's own call at the
    current threshold, not a later call from another run."""
    human: dict[int, tuple[int, str]] = {}
    for row_id, hid, status in db.execute(
        select(Coding.id, Coding.highlight_id, Coding.status).where(
            Coding.code_id == code.id, Coding.highlight_id.in_(ids), Coding.is_ai_generated.is_(False)
        )
    ):
        if hid not in human or row_id > human[hid][0]:
            human[hid] = (row_id, status)
    bulk_call: dict[int, tuple[int, float]] = {}
    for row_id, hid, p in db.execute(
        select(Coding.id, Coding.highlight_id, Coding.ai_probability).where(
            Coding.code_id == code.id, Coding.highlight_id.in_(ids), Coding.run_id == run_id,
            Coding.is_ai_generated.is_(True),
        )
    ):
        if hid not in bulk_call or row_id > bulk_call[hid][0]:
            bulk_call[hid] = (row_id, p)
    agreed = sum(
        1
        for hid, (_, status) in human.items()
        if hid in bulk_call and (status == "applied") == (bulk_call[hid][1] >= code.threshold)
    )
    return {"shown": len(ids), "judged": len(human), "agreed": agreed}


def mark_complete(
    db_t: Session, db_c: Session, code_id: int, note: str | None, spot_check_ids: list[int]
) -> CodeCompletion:
    """Needs a finished, current bulk run (state "done", gaps allowed). `spot_check` is
    {shown, judged, agreed, unanswered}, or only {unanswered} when no ids are given, where
    `unanswered` is the run's gaps; repeated ids count once."""
    from . import bulk_state, search_run

    if bulk_state.state(db_t, db_c, code_id)["state"] != "done":
        raise CompletionConflict("Marking a code complete needs a finished, current bulk run.")
    if is_complete(db_t, code_id):
        raise CompletionConflict("This code is already complete.")
    run = search_run.current_bulk_run(db_t, code_id)
    ids = list(dict.fromkeys(spot_check_ids))
    spot_check = _spot_check(db_t, db_t.get(Code, code_id), run.id, ids) if ids else {}
    spot_check["unanswered"] = bulk_state.gaps(run)
    return _write(db_t, code_id, COMPLETED, note=note, spot_check=spot_check, bulk_run_id=run.id)


def reopen(db: Session, code_id: int) -> CodeCompletion:
    _check_code(db, code_id)
    if not is_complete(db, code_id):
        raise CompletionConflict("This code is not complete.")
    return _write(db, code_id, REOPENED)


def reopen_after_change(db: Session, code_id: int) -> None:
    """Adds a "reopened" row when the code is complete, and cancels the code's running bulk run.
    Doesn't commit: it joins the caller's transaction, which writes the change itself."""
    from . import search_run

    search_run.cancel_running_bulk(db, code_id)
    if is_complete(db, code_id):
        db.add(CodeCompletion(code_id=code_id, action=REOPENED, created_by=get_config().user_id))


def dismiss_flag(db: Session, code_id: int) -> CodeCompletion:
    """Needs a done current bulk run, since there is no corrections flag without one."""
    from . import search_run

    _check_code(db, code_id)
    run = search_run.current_bulk_run(db, code_id)
    if run is None or run.status != "done":
        raise CompletionConflict("There is no corrections flag to dismiss without a finished, current bulk run.")
    return _write(db, code_id, FLAG_DISMISSED, bulk_run_id=run.id)


def serialize(row: CodeCompletion) -> dict:
    return {
        "id": row.id,
        "code_id": row.code_id,
        "action": row.action,
        "note": row.note,
        "spot_check": row.spot_check,
        "bulk_run_id": row.bulk_run_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
