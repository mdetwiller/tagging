from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import models  # noqa: F401  registers tables on Base
from .auth import TenantMiddleware, session_secret
from .config import get_config
from .db import TaggingSession, create_tagging_tables, tagging_engine
from .routers import activity, bulk, codebook, drift, embeddings, export, review, runs, session
from .services import workspaces
from .services.drift import fail_orphaned_scores
from .services.search_run import fail_orphaned_runs
from .tenant import use_schema


def _fail_orphans() -> None:
    with TaggingSession() as db:
        fail_orphaned_runs(db)
        fail_orphaned_scores(db)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if get_config().hosted:
        session_secret()
        # Tester schemas are created and migrated only by scripts/admin.py.
        for schema in workspaces.active_tester_schemas(tagging_engine):
            with use_schema(schema):
                _fail_orphans()
    else:
        create_tagging_tables()
        _fail_orphans()
    yield


app = FastAPI(title="Tagging prototype", lifespan=lifespan)
config = get_config()

# Added before CORS, so CORS is outermost and a 401 still carries CORS headers.
app.add_middleware(TenantMiddleware)

# The frontend calls the backend directly (no Vite proxy), so it needs CORS.
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.hosted_settings.allowed_origins if config.hosted else ["http://localhost:5176"],
    allow_methods=["*"],
    allow_headers=["*"],
    # The frontend saves /export under the server's dated filename.
    expose_headers=["Content-Disposition"],
)

app.include_router(session.router)
app.include_router(codebook.router)
app.include_router(codebook.codes_router)
app.include_router(codebook.versions_router)
app.include_router(embeddings.router)
app.include_router(runs.router)
app.include_router(review.router)
app.include_router(export.router)
app.include_router(drift.router)
app.include_router(bulk.router)
app.include_router(activity.router)


@app.get("/health")
def health() -> dict:
    return {"ok": True, "hosted": get_config().hosted}
