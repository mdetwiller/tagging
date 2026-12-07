from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from .. import auth
from ..config import get_config
from ..db import tagging_engine
from ..schemas import SessionRequest
from ..services import workspaces

router = APIRouter(prefix="/session", tags=["session"])

NOT_HOSTED = "Sign-in exists only in hosted mode"

# Wrong-code times per client IP, kept in memory; a restart clears them.
_failures: dict[str, deque[float]] = {}
_failures_lock = threading.Lock()


def clear_failures() -> None:
    with _failures_lock:
        _failures.clear()


def _recent_failures(ip: str, now: float) -> deque[float]:
    window = get_config().hosted_settings.login_window_seconds
    times = _failures.setdefault(ip, deque())
    while times and times[0] <= now - window:
        times.popleft()
    return times


def _require_hosted() -> None:
    if not get_config().hosted:
        raise HTTPException(status_code=404, detail=NOT_HOSTED)


@router.post("")
def create_session(body: SessionRequest, request: Request) -> dict:
    _require_hosted()
    ip = request.client.host if request.client else "unknown"
    max_failures = get_config().hosted_settings.login_max_failures
    with _failures_lock:
        if len(_recent_failures(ip, time.monotonic())) >= max_failures:
            raise HTTPException(status_code=429, detail="Too many wrong codes. Try again later.")
    tester = workspaces.find_tester(tagging_engine, body.code)
    if tester is None:
        with _failures_lock:
            now = time.monotonic()
            _recent_failures(ip, now).append(now)
        raise HTTPException(status_code=401, detail="That access code didn't work")
    return {
        "token": auth.make_token(tester.id, datetime.now(timezone.utc)),
        "tester": {"id": tester.id, "label": tester.label},
    }


@router.get("/me")
def me(request: Request) -> dict:
    _require_hosted()
    tester = getattr(request.state, "tester", None)
    if tester is None:
        raise HTTPException(status_code=401, detail=auth.ENTER_CODE)
    return tester
