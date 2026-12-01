from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import get_cortico_db, get_tagging_db
from ..services import bulk_state
from ..services.codebook_edit import CodeNotFound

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


@router.get("/bulk/overview")
def overview(db: Session = Depends(get_tagging_db), db_c: Session = Depends(get_cortico_db)) -> dict:
    return bulk_state.overview(db, db_c)
