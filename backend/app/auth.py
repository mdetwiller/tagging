from __future__ import annotations

import hashlib
import hmac
import os
import re
from datetime import datetime, timedelta, timezone

import anyio
from fastapi import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import get_config
from .models_admin import Tester
from .tenant import use_schema

ENTER_CODE = "Enter your access code"
RESEARCHER_ONLY = "Only the researcher can do this, with the admin script"
# Paths reachable without a token in hosted mode.
OPEN_PATHS = frozenset({"/health", "/session"})
_TOKEN = re.compile(r"([0-9]{1,18})\.([0-9]{1,18})\.([0-9a-f]{64})")
# A short HMAC key could be guessed offline from a single token.
MIN_SECRET_LENGTH = 32


def session_secret() -> bytes:
    """SESSION_SECRET from the environment only, never a .env file."""
    secret = os.environ.get("SESSION_SECRET")
    if not secret:
        raise RuntimeError("SESSION_SECRET must be set in the environment in hosted mode")
    if len(secret) < MIN_SECRET_LENGTH:
        raise RuntimeError(f"SESSION_SECRET must be at least {MIN_SECRET_LENGTH} characters long in hosted mode")
    return secret.encode()


def _sign(payload: str) -> str:
    return hmac.new(session_secret(), payload.encode(), hashlib.sha256).hexdigest()


def make_token(tester_id: int, now: datetime) -> str:
    expiry = int((now + timedelta(hours=get_config().hosted_settings.token_ttl_hours)).timestamp())
    payload = f"{int(tester_id)}.{expiry}"
    return f"{payload}.{_sign(payload)}"


def read_token(token: str, now: datetime) -> int | None:
    """The tester id the token names, or None if it is malformed, forged or expired."""
    match = _TOKEN.fullmatch(token)
    if match is None:
        return None
    tester_id, expiry, signature = match.groups()
    if not hmac.compare_digest(_sign(f"{tester_id}.{expiry}"), signature):
        return None
    if int(expiry) <= now.timestamp():
        return None
    return int(tester_id)


def load_tester(tester_id: int) -> Tester | None:
    """The active tester with this id."""
    from .db import tagging_engine
    from .services import workspaces

    return workspaces.find_tester_by_id(tagging_engine, tester_id)


def researcher_only() -> None:
    """A route dependency: testers can't call the route in hosted mode."""
    if get_config().hosted:
        raise HTTPException(status_code=403, detail=RESEARCHER_ONLY)


def _bearer(scope: Scope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            return token.strip() if scheme.lower() == "bearer" else None
    return None


class TenantMiddleware:
    """In hosted mode, every request except OPTIONS and OPEN_PATHS needs a valid token for an
    active tester, and runs inside that tester's schema. Pure ASGI, so the schema is set in the
    context that the endpoint and its threadpool dependencies copy."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or not get_config().hosted
            or scope["method"] == "OPTIONS"
            or scope["path"] in OPEN_PATHS
        ):
            await self.app(scope, receive, send)
            return
        token = _bearer(scope)
        tester_id = read_token(token, datetime.now(timezone.utc)) if token else None
        tester = await anyio.to_thread.run_sync(load_tester, tester_id) if tester_id is not None else None
        if tester is None:
            await JSONResponse({"detail": ENTER_CODE}, status_code=401)(scope, receive, send)
            return
        scope.setdefault("state", {})["tester"] = {"id": tester.id, "label": tester.label}
        with use_schema(tester.schema_name):
            await self.app(scope, receive, send)
