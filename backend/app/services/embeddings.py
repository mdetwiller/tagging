from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

import numpy as np
from sqlalchemy import MetaData, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..config import get_config
from ..db import CorticoSession, TaggingSession
from ..models import Code, CodeExemplar, Codebook, EmbeddingBlob, _now
from ..models_admin import CORTICO_SCHEMA
from ..models_cortico import Highlight
from ..tenant import tenant_key

MAX_EXEMPLARS = 3
EXEMPLAR_WORDS = 80
OPENAI_BATCH = 256

# Each kind is a vector file plus an id file whose order matches the vector rows.
HIGHLIGHTS = ("highlights.npy", "highlight_ids.json")
CODES = ("codes.npy", "code_ids.json")

log = logging.getLogger(__name__)

# Hosted mode keeps each kind in one EmbeddingBlob row: codes in the tester's schema, highlights
# in the shared schema, which the app only reads.
SHARED_SCHEMA = CORTICO_SCHEMA
_DB_KIND = {HIGHLIGHTS: "highlights", CODES: "codes"}
_shared_blob = EmbeddingBlob.__table__.to_metadata(MetaData(), schema=CORTICO_SCHEMA)


# Set by the admin script, which is not hosted itself, to keep a tester's code vectors in that
# tester's schema through its own database connection.
_storage_bind: ContextVar[Engine | None] = ContextVar("embeddings_storage_bind", default=None)


@contextmanager
def stored_through(bind: Engine) -> Iterator[None]:
    """Code vectors load from and save to the current tester schema through `bind`."""
    token = _storage_bind.set(bind)
    try:
        yield
    finally:
        _storage_bind.reset(token)


def _use_db_storage() -> bool:
    return get_config().hosted or _storage_bind.get() is not None


def _tagging_session() -> Session:
    bind = _storage_bind.get()
    return TaggingSession(bind=bind) if bind is not None else TaggingSession()


class EmbeddingClient(Protocol):
    def embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        """Vectors in input order, and the tokens the call used."""
        ...


class NoCodeVector(LookupError):
    pass


class OpenAIEmbeddingClient:
    """Paid. Never construct this in tests."""

    def __init__(self, timeout: float | None = None, max_retries: int | None = None) -> None:
        """timeout and max_retries left as None keep the OpenAI SDK's defaults."""
        config = get_config()
        api_key = config.openai_api_key()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set in the environment or backend/.env.")
        from openai import OpenAI

        limits: dict = {}
        if timeout is not None:
            limits["timeout"] = timeout
        if max_retries is not None:
            limits["max_retries"] = max_retries
        self._client = OpenAI(api_key=api_key, base_url=config.openai_base_url() or None, **limits)
        self._model = config.embeddings.model

    def embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        vectors: list[list[float]] = []
        tokens = 0
        for start in range(0, len(texts), OPENAI_BATCH):
            response = self._client.embeddings.create(
                model=self._model, input=texts[start : start + OPENAI_BATCH]
            )
            vectors.extend(item.embedding for item in sorted(response.data, key=lambda d: d.index))
            tokens += response.usage.total_tokens
        return vectors, tokens


# Code vectors are cached per tester. Hosted highlight vectors are one shared copy, cached once.
# Local mode keeps a copy per tester key, though every tester there reads the same files.
_cache: dict[tuple[str, tuple[str, str]], tuple[list[int], np.ndarray]] = {}


def _empty() -> tuple[list[int], np.ndarray]:
    return [], np.zeros((0, 0), dtype=np.float32)


def clear_cache() -> None:
    _cache.clear()


def _cache_key(kind: tuple[str, str]) -> tuple[str, tuple[str, str]]:
    if kind == HIGHLIGHTS and _use_db_storage():
        return (SHARED_SCHEMA, kind)
    return (tenant_key(), kind)


def _load(kind: tuple[str, str]) -> tuple[list[int], np.ndarray]:
    key = _cache_key(kind)
    cached = _cache.get(key)
    if cached is not None:
        return cached
    ids, vectors = _load_db(kind) if _use_db_storage() else _load_file(kind)
    if ids:
        _cache[key] = (ids, vectors)
    return ids, vectors


def _load_db(kind: tuple[str, str]) -> tuple[list[int], np.ndarray]:
    if kind == HIGHLIGHTS:
        with CorticoSession() as db_c:
            row = db_c.execute(
                select(_shared_blob).where(_shared_blob.c.kind == _DB_KIND[kind]),
                execution_options={"schema_translate_map": {CORTICO_SCHEMA: SHARED_SCHEMA}},
            ).first()
    else:
        with _tagging_session() as db_t:
            row = db_t.get(EmbeddingBlob, _DB_KIND[kind])
    if row is None:
        return _empty()
    ids = [int(i) for i in row.ids]
    return ids, np.frombuffer(row.vectors, dtype=np.float32).reshape(len(ids), row.dim)


def _load_file(kind: tuple[str, str]) -> tuple[list[int], np.ndarray]:
    directory = get_config().embeddings.dir_abspath
    vec_path, ids_path = directory / kind[0], directory / kind[1]
    if not vec_path.exists() or not ids_path.exists():
        return _empty()
    ids = json.loads(ids_path.read_text())
    vectors = np.load(vec_path)
    if len(ids) != vectors.shape[0]:
        # A crash between the two renames in _save; the next embed_all redoes the pair.
        return _empty()
    return ids, vectors


def _save(kind: tuple[str, str], ids: list[int], vectors: np.ndarray) -> None:
    vectors = vectors.astype(np.float32)
    if _use_db_storage():
        _save_db(kind, ids, vectors)
    else:
        _save_file(kind, ids, vectors)
    _cache[_cache_key(kind)] = (list(ids), vectors)


def _save_db(kind: tuple[str, str], ids: list[int], vectors: np.ndarray) -> None:
    if kind == HIGHLIGHTS:
        raise RuntimeError("Hosted mode never writes highlight vectors; the admin script loads them.")
    with _tagging_session() as db_t:
        db_t.merge(
            EmbeddingBlob(
                kind=_DB_KIND[kind],
                ids=[int(i) for i in ids],
                vectors=np.ascontiguousarray(vectors).tobytes(),
                dim=int(vectors.shape[1]),
                updated_at=_now(),
            )
        )
        db_t.commit()


def _save_file(kind: tuple[str, str], ids: list[int], vectors: np.ndarray) -> None:
    directory = get_config().embeddings.dir_abspath
    vec_path, ids_path = directory / kind[0], directory / kind[1]
    vec_tmp, ids_tmp = vec_path.with_suffix(".npy.tmp"), ids_path.with_suffix(".json.tmp")
    with open(vec_tmp, "wb") as f:
        np.save(f, vectors)
    ids_tmp.write_text(json.dumps(ids))
    os.replace(vec_tmp, vec_path)
    os.replace(ids_tmp, ids_path)


def _normalise(vectors: list[list[float]]) -> np.ndarray:
    arr = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return arr / np.where(norms == 0, 1, norms)


def _merge(
    kind: tuple[str, str], new_ids: list[int], new_vectors: np.ndarray
) -> None:
    """Replaces rows for ids already stored and appends the rest, then saves."""
    ids, vectors = _load(kind)
    ids = list(ids)
    if vectors.size and vectors.shape[1] != new_vectors.shape[1]:
        raise ValueError(
            f"Stored {kind[0]} vectors have dimension {vectors.shape[1]}, new ones "
            f"{new_vectors.shape[1]}. Delete the embeddings directory to re-embed everything."
        )
    vectors = vectors.copy() if vectors.size else np.zeros((0, new_vectors.shape[1]), np.float32)
    row_of = {hid: i for i, hid in enumerate(ids)}
    appended: list[np.ndarray] = []
    for hid, vec in zip(new_ids, new_vectors):
        if hid in row_of:
            vectors[row_of[hid]] = vec
        else:
            row_of[hid] = len(ids)
            ids.append(hid)
            appended.append(vec)
    if appended:
        vectors = np.vstack([vectors, np.stack(appended)])
    _save(kind, ids, vectors)


def code_query_text(code: Code, exemplars: list[CodeExemplar]) -> str:
    parts = [f"{code.name}. {code.definition}"]
    for exemplar in exemplars[:MAX_EXEMPLARS]:
        parts.append(" ".join(exemplar.text.split()[:EXEMPLAR_WORDS]))
    return "\n".join(parts)


def _estimate_tokens(text: str) -> int:
    return len(text) // 4


def _current_active_codes(db_t: Session) -> list[Code]:
    codebook = db_t.scalars(select(Codebook).order_by(Codebook.id.desc()).limit(1)).first()
    if codebook is None:
        return []
    return list(
        db_t.scalars(
            select(Code)
            .where(Code.codebook_id == codebook.id, Code.status == "ACTIVE")
            .order_by(Code.id)
        )
    )


def _stale_codes(db_t: Session) -> list[Code]:
    embedded = set(_load(CODES)[0])
    return [c for c in _current_active_codes(db_t) if c.query_stale or c.id not in embedded]


def stale_code_ids(db_t: Session) -> set[int]:
    """Active codes of the current codebook with no query vector, or one older than their
    name or definition."""
    return {c.id for c in _stale_codes(db_t)}


def current_active_codes(db_t: Session) -> list[Code]:
    return _current_active_codes(db_t)


def _code_texts(db_t: Session, codes: list[Code]) -> list[str]:
    texts = []
    for code in codes:
        exemplars = list(
            db_t.scalars(
                select(CodeExemplar)
                .where(CodeExemplar.code_id == code.id)
                .order_by(CodeExemplar.id)
                .limit(MAX_EXEMPLARS)
            )
        )
        texts.append(code_query_text(code, exemplars))
    return texts


def _missing_highlights(db_c: Session) -> tuple[int, list[tuple[int, str]]]:
    embedded = set(_load(HIGHLIGHTS)[0])
    rows = db_c.execute(select(Highlight.id, Highlight.text).order_by(Highlight.id)).all()
    return len(rows), [(hid, text) for hid, text in rows if hid not in embedded]


def estimate(db_c: Session, db_t: Session) -> dict:
    total, missing = _missing_highlights(db_c)
    stale = _stale_codes(db_t)
    tokens = sum(_estimate_tokens(t) for _, t in missing)
    tokens += sum(_estimate_tokens(t) for t in _code_texts(db_t, stale))
    return {
        "highlights_total": total,
        "highlights_embedded": total - len(missing),
        "stale_codes": len(stale),
        "est_tokens": tokens,
        "est_usd": tokens * get_config().embeddings.usd_per_million_tokens / 1_000_000,
    }


def embed_all(db_c: Session, db_t: Session, client: EmbeddingClient) -> dict:
    """Embeds highlights without a vector and stale code queries. Saves after every batch,
    so an interrupted run keeps what it paid for and the next run resumes."""
    batch_size = get_config().embeddings.batch_size
    tokens_used = 0

    _, missing = _missing_highlights(db_c)
    for start in range(0, len(missing), batch_size):
        batch = missing[start : start + batch_size]
        vectors, tokens = client.embed([text for _, text in batch])
        tokens_used += tokens
        _merge(HIGHLIGHTS, [hid for hid, _ in batch], _normalise(vectors))

    stale = _stale_codes(db_t)
    texts = _code_texts(db_t, stale)
    for start in range(0, len(stale), batch_size):
        batch = stale[start : start + batch_size]
        vectors, tokens = client.embed(texts[start : start + batch_size])
        tokens_used += tokens
        _merge(CODES, [c.id for c in batch], _normalise(vectors))
        for code in batch:
            code.query_stale = False
        db_t.commit()

    return {"tokens_used": tokens_used}


def embed_codes(db_t: Session, client: EmbeddingClient, code_ids: list[int]) -> int:
    """Embeds the query of each given code (unknown ids are skipped) and clears its
    query_stale. Code vectors are stored apart from the highlight matrix, so this works before
    the first full embed. Returns the tokens used."""
    codes = [c for c in (db_t.get(Code, cid) for cid in dict.fromkeys(code_ids)) if c is not None]
    if not codes:
        return 0
    vectors, tokens = client.embed(_code_texts(db_t, codes))
    _merge(CODES, [c.id for c in codes], _normalise(vectors))
    for code in codes:
        code.query_stale = False
    db_t.commit()
    return tokens


def reembed_after_change(db_t: Session, code_ids: list[int]) -> None:
    """Re-embeds the queries of codes whose name or definition just changed (a small paid call
    the researcher approved without a prompt). Call only after the change has committed. Never
    raises: on any failure the codes stay query_stale, so a find-more run gives its usual 409.
    It runs inside the edit's request, so its client has a short timeout and no retries."""
    if not code_ids:
        return
    try:
        client = OpenAIEmbeddingClient(timeout=get_config().embeddings.reembed_timeout_seconds, max_retries=0)
        embed_codes(db_t, client, code_ids)
    except Exception as exc:  # noqa: BLE001  the edit is saved; only the refresh failed
        db_t.rollback()
        log.warning("Automatic re-embed of codes %s failed (%s); their queries stay stale.", code_ids, type(exc).__name__)


def rank_candidates(code_id: int) -> list[int]:
    """Ids in the current highlight table (in hosted mode, the tester's view) by cosine
    similarity to the code's query vector, most similar first."""
    code_ids, code_vectors = _load(CODES)
    try:
        query = code_vectors[code_ids.index(code_id)]
    except ValueError:
        raise NoCodeVector(
            f"Code {code_id} has no query embedding yet; run POST /embeddings first."
        ) from None
    highlight_ids, highlight_vectors = _load(HIGHLIGHTS)
    if not highlight_ids:
        return []
    with CorticoSession() as db_c:
        present = set(db_c.scalars(select(Highlight.id)))
    order = np.argsort(-(highlight_vectors @ query), kind="stable")
    return [highlight_ids[i] for i in order if highlight_ids[i] in present]
