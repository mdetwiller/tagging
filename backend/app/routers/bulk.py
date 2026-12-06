from __future__ import annotations

import random

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import get_cortico_db, get_tagging_db
from ..schemas import CompleteRequest
from ..services import bulk_state, completion, search_run
from ..services.codebook_edit import CodeNotFound
from ..services.completion import CompletionConflict

router = APIRouter(tags=["bulk"])


def _code_404(code_id: int) -> HTTPException:
    return HTTPException(status_code=404, detail=f"Code {code_id} not found.")


@router.get("/codes/{code_id}/bulk")
def state(
    code_id: int,
    db: Session = Depends(get_tagging_db),
    db_c: Session = Depends(get_cortico_db),
) -> dict:
    try:
        return bulk_state.state(db, db_c, code_id)
    except CodeNotFound as exc:
        raise _code_404(code_id) from exc


@router.get("/codes/{code_id}/bulk/highlights")
def highlights(
    code_id: int,
    page: int = 0,
    db: Session = Depends(get_tagging_db),
    db_c: Session = Depends(get_cortico_db),
) -> dict:
    try:
        return bulk_state.bulk_highlights(db, db_c, code_id, page)
    except CodeNotFound as exc:
        raise _code_404(code_id) from exc


@router.get("/codes/{code_id}/bulk/corrections")
def corrections(
    code_id: int,
    db: Session = Depends(get_tagging_db),
    db_c: Session = Depends(get_cortico_db),
) -> dict:
    try:
        return bulk_state.bulk_corrections(db, db_c, code_id)
    except CodeNotFound as exc:
        raise _code_404(code_id) from exc


@router.get("/bulk/overview")
def overview(db: Session = Depends(get_tagging_db), db_c: Session = Depends(get_cortico_db)) -> dict:
    return bulk_state.overview(db, db_c)


@router.get("/bulk/corrections")
def all_corrections(db: Session = Depends(get_tagging_db), db_c: Session = Depends(get_cortico_db)) -> dict:
    return {"codes": bulk_state.all_corrections(db, db_c)}


@router.get("/codes/{code_id}/bulk/spot_check")
def spot_check(
    code_id: int,
    db: Session = Depends(get_tagging_db),
    db_c: Session = Depends(get_cortico_db),
) -> dict:
    try:
        run = search_run.current_bulk_run(db, code_id)
        return bulk_state.spot_check(db, db_c, code_id, random.Random(run.id if run is not None else 0))
    except CodeNotFound as exc:
        raise _code_404(code_id) from exc


@router.post("/codes/{code_id}/complete")
def complete(
    code_id: int,
    body: CompleteRequest,
    db: Session = Depends(get_tagging_db),
    db_c: Session = Depends(get_cortico_db),
) -> dict:
    try:
        return completion.serialize(completion.mark_complete(db, db_c, code_id, body.note, body.spot_check_ids))
    except CodeNotFound as exc:
        raise _code_404(code_id) from exc
    except CompletionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/codes/{code_id}/reopen")
def reopen(code_id: int, db: Session = Depends(get_tagging_db)) -> dict:
    try:
        return completion.serialize(completion.reopen(db, code_id))
    except CodeNotFound as exc:
        raise _code_404(code_id) from exc
    except CompletionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/codes/{code_id}/flag/dismiss")
def dismiss_flag(code_id: int, db: Session = Depends(get_tagging_db)) -> dict:
    try:
        return completion.serialize(completion.dismiss_flag(db, code_id))
    except CodeNotFound as exc:
        raise _code_404(code_id) from exc
    except CompletionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
