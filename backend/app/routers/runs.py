from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_config
from ..db import get_tagging_db
from ..models import SearchRun
from ..schemas import RunRequest
from ..services import judgments, search_run

router = APIRouter(prefix="/runs", tags=["runs"])


def _serialize_run(run: SearchRun) -> dict:
    return {
        "id": run.id,
        "scope_code_id": run.scope_code_id,
        "status": run.status,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "requests": run.requests,
        "tokens_used": run.tokens_used,
        "summary": run.summary,
    }


@router.post("", status_code=202)
def start(body: RunRequest | None = None) -> dict:
    if body and body.rescore_sample and body.code_id is None:
        raise HTTPException(status_code=400, detail="A sample rerun needs a code_id.")
    if body and body.bulk and body.code_id is None:
        raise HTTPException(status_code=400, detail="A bulk run needs a code_id.")
    if body and body.bulk and body.rescore_sample:
        raise HTTPException(status_code=400, detail="Choose a bulk run or a sample rerun, not both.")
    try:
        if body and body.bulk:
            run_id = search_run.start_bulk(body.code_id)
        else:
            run_id = search_run.start_run(
                body.code_id if body else None, rescore_sample=bool(body and body.rescore_sample)
            )
    except search_run.ScopeCodeNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except search_run.RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run_id": run_id}


@router.post("/{run_id}/cancel", status_code=202)
def cancel(run_id: int) -> dict:
    """Stops a running bulk run after its current batch; its status becomes "cancelled"."""
    try:
        search_run.cancel(run_id)
    except search_run.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except search_run.RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run_id": run_id}


@router.post("/{run_id}/resume", status_code=202)
def resume(run_id: int) -> dict:
    """Restarts a cancelled or failed bulk run on the same row, asking only what is left."""
    try:
        search_run.resume_bulk(run_id)
    except search_run.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except search_run.RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run_id": run_id}


@router.get("/latest")
def latest(db: Session = Depends(get_tagging_db)) -> dict:
    run = db.scalars(select(SearchRun).order_by(SearchRun.id.desc()).limit(1)).first()
    if run is None:
        raise HTTPException(status_code=404, detail="No search runs yet.")
    return _serialize_run(run)


@router.get("/overview")
def overview(db: Session = Depends(get_tagging_db)) -> dict:
    """The configured sample size, each code's current sample result, and the latest find-more
    run per code. Both maps are keyed by code id as a string."""
    samples = {
        str(code_id): {"run_id": run_id, **progress}
        for code_id, (run_id, progress) in judgments.current_samples(db).items()
    }
    find_more: dict[str, dict] = {}
    for run in db.scalars(
        select(SearchRun).where(SearchRun.scope_code_id.is_not(None)).order_by(SearchRun.id.desc())
    ):
        find_more.setdefault(str(run.scope_code_id), _serialize_run(run))
    return {"sample_size": get_config().search.sample_size, "samples": samples, "find_more": find_more}


@router.get("/{run_id}")
def get_run(run_id: int, db: Session = Depends(get_tagging_db)) -> dict:
    run = db.get(SearchRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Search run {run_id} does not exist.")
    return _serialize_run(run)
