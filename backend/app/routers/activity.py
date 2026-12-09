from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_tagging_db
from ..schemas import ActivityPingRequest
from ..services import usage

router = APIRouter(tags=["activity"])


@router.post("/activity")
def ping(body: ActivityPingRequest, db: Session = Depends(get_tagging_db)) -> dict:
    usage.record_ping(db, body.active_seconds)
    return {"ok": True}
