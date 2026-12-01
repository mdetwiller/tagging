from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import models  # noqa: F401  registers tables on Base
from .db import Base, TaggingSession, tagging_engine
from .routers import bulk, codebook, drift, embeddings, export, review, runs
from .services.drift import fail_orphaned_scores
from .services.search_run import fail_orphaned_runs


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=tagging_engine)
    with TaggingSession() as db:
        fail_orphaned_runs(db)
        fail_orphaned_scores(db)
    yield


app = FastAPI(title="Tagging prototype", lifespan=lifespan)

# The frontend calls the backend directly (no Vite proxy), so it needs CORS.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5176"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(codebook.router)
app.include_router(codebook.codes_router)
app.include_router(codebook.versions_router)
app.include_router(embeddings.router)
app.include_router(runs.router)
app.include_router(review.router)
app.include_router(export.router)
app.include_router(drift.router)
app.include_router(bulk.router)


@app.get("/health")
def health() -> dict:
    return {"ok": True}
