from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import re
import secrets
from collections.abc import Iterable
from pathlib import Path

import numpy as np
from sqlalchemy import select, text, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session

from .. import models_cortico  # noqa: F401  registers the Cortico tables on CorticoBase
from ..config import get_config
from ..db import Base, CorticoBase, TaggingSession
from ..models import EmbeddingBlob, _now
from ..models_admin import AdminBase, CorticoCode, SharedNames, Tester, TesterHighlight
from ..tenant import check_schema_name, use_schema
from . import codebook_import, embeddings, marks, usage

__all__ = ["use_schema"]

# Read at call time, so tests can swap in stand-ins.
DEFAULT_NAMES = SharedNames()

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 12
CORTICO_VIEWS = ("highlight", "conversation", "project", "snippet", "guidequestion", "highlight_speaker")
# The highlights file's own column names for fields that are never loaded.
NOT_LOADED = ("user_id", "user_name", "secret", "highlight_share_id", "listen_count")
REVIEW_STATUS = "ACCEPTED"

_ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _names() -> SharedNames:
    return DEFAULT_NAMES


SCRAM_ITERATIONS = 4096


class RoleSetupError(RuntimeError):
    """The role statement failed; carries the server's reason, never the statement."""


def scram_verifier(password: str, salt: bytes | None = None) -> str:
    """A SCRAM-SHA-256 verifier for `password`, in the form Postgres stores, so the plaintext
    never reaches the server or its statement log."""
    if not password.isascii():
        # Postgres SASLpreps non-ASCII passwords at login; this side does not.
        raise ValueError("the app role password must be ASCII")
    salt = salt if salt is not None else secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, SCRAM_ITERATIONS)
    client_key = hmac.new(salted, b"Client Key", "sha256").digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", "sha256").digest()
    b64 = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
    return f"SCRAM-SHA-256${SCRAM_ITERATIONS}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def normalize_code(code: str) -> str:
    return code.replace(" ", "").replace("-", "").upper()


def hash_code(code: str) -> str:
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()


def _new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def schema_for_label(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40].rstrip("_")
    if not slug:
        raise ValueError(f"label {label!r} has no letters or digits to name a schema with")
    return check_schema_name(f"t_{slug}")


def _admin_session(engine: Engine | Connection) -> Session:
    return Session(bind=engine.execution_options(schema_translate_map=_names().schema_map(_names().admin)))


# Database and shared Cortico data.


def setup_database(admin_engine: Engine, app_role: str, app_password: str) -> None:
    """Creates the admin and cortico schemas, the app's login role and its grants. Idempotent;
    a re-run resets the role's password."""
    names = _names()
    if not _ROLE.match(app_role):
        raise ValueError(f"invalid role name: {app_role!r}")
    verifier = scram_verifier(app_password)
    with admin_engine.begin() as conn:
        exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": app_role}).first()
        verb = "ALTER" if exists else "CREATE"
        try:
            # Sent to the driver as is: text() would read the verifier's ":" runs as bind names.
            conn.exec_driver_sql(f"{verb} ROLE \"{app_role}\" LOGIN PASSWORD '{verifier}'")
        except StatementError as exc:
            diag = getattr(exc.orig, "diag", None)
            reason = getattr(diag, "message_primary", None) or type(exc.orig).__name__
            raise RoleSetupError(f"could not {verb.lower()} role {app_role}: {reason}") from None
        for schema in (names.admin, names.cortico):
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
            conn.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{app_role}"'))
        AdminBase.metadata.create_all(
            conn.execution_options(schema_translate_map=names.schema_map(names.admin)),
            tables=[Tester.__table__, TesterHighlight.__table__],
        )
        conn.execute(
            text(f'GRANT SELECT ON "{names.admin}".tester, "{names.admin}".tester_highlight TO "{app_role}"')
        )


def _removed_ids(data: dict) -> set[int]:
    # "duplicates" and "contained" entries are {"id", "duplicate_of" | "contained_in"};
    # the other lists hold bare ids. Only "id" is removed.
    return {
        int(i["id"] if isinstance(i, dict) else i)
        for ids in (data.get("removed") or {}).values()
        for i in ids
    }


def _count_rows(conn: Connection, schema: str, table: str) -> int:
    return conn.execute(text(f'SELECT count(*) FROM "{schema}"."{table}"')).scalar()


def load_cortico(admin_engine: Engine, data: dict) -> dict:
    """Loads a Cortico highlights export into the cortico schema, skipping every id listed
    under `removed`. Returns how many rows were added; a re-run with the same file adds none."""
    from sqlalchemy.dialects.postgresql import insert

    names = _names()
    removed = _removed_ids(data)
    highlights = [h for h in data["highlights"] if int(h["id"]) not in removed]
    conversations = {
        int(h["conversation_id"]): {
            "id": int(h["conversation_id"]),
            "project_id": h.get("project_id", data.get("project_id")),
            "title": h.get("conversation_title") or f"Conversation {h['conversation_id']}",
        }
        for h in highlights
    }
    project_ids = {c["project_id"] for c in conversations.values() if c["project_id"] is not None}
    tables = {
        "project": (models_cortico.Project, [{"id": p, "name": f"Project {p}"} for p in sorted(project_ids)]),
        "conversation": (models_cortico.Conversation, list(conversations.values())),
        "highlight": (
            models_cortico.Highlight,
            [
                {
                    "id": int(h["id"]),
                    "conversation_id": int(h["conversation_id"]),
                    "text": h["content"],
                    "start_offset": h["audio_start_offset"],
                    "end_offset": h["audio_end_offset"],
                    "review_status": REVIEW_STATUS,
                }
                for h in highlights
            ],
        ),
        "cortico_code": (
            CorticoCode,
            [
                {"highlight_id": int(h["id"]), "code_name": name}
                for h in highlights
                for name in dict.fromkeys(h.get("codes") or [])
            ],
        ),
    }
    added: dict[str, int] = {}
    with admin_engine.begin() as conn:
        conn = conn.execution_options(schema_translate_map=names.schema_map(names.cortico))
        CorticoBase.metadata.create_all(conn)
        CorticoCode.__table__.create(conn, checkfirst=True)
        EmbeddingBlob.__table__.create(conn, checkfirst=True)
        for name, (model, rows) in tables.items():
            before = _count_rows(conn, names.cortico, model.__tablename__)
            if rows:
                conn.execute(insert(model.__table__).on_conflict_do_nothing(), rows)
            added[name] = _count_rows(conn, names.cortico, model.__tablename__) - before
        readable = ", ".join(f'"{names.cortico}"."{t}"' for t in (*CORTICO_VIEWS, "embedding_blob"))
        conn.execute(text(f'GRANT SELECT ON {readable} TO "{names.app_role}"'))
    return {"highlights": added["highlight"], "conversations": added["conversation"], "codes": added["cortico_code"]}


def load_speakers(admin_engine: Engine, data: dict) -> dict:
    """Loads a speakers file (scripts/fetch_speakers.py) into cortico.highlight_speaker, for
    highlights already loaded, and rebuilds every tester's views so they can read it. A
    highlight already there gets the file's values. Returns {"loaded", "skipped"}: skipped are
    the file's highlights that load-cortico did not load."""
    from sqlalchemy.dialects.postgresql import insert

    names = _names()
    table = models_cortico.HighlightSpeaker.__table__
    with admin_engine.begin() as conn:
        conn = conn.execution_options(schema_translate_map=names.schema_map(names.cortico))
        table.create(conn, checkfirst=True)
        known = set(conn.execute(select(models_cortico.Highlight.id)).scalars())
        rows = [
            {
                "highlight_id": int(hid),
                "speaker": entry.get("speaker"),
                "speakers": ", ".join(entry.get("speakers") or []) or None,
            }
            for hid, entry in (data.get("highlights") or {}).items()
            if int(hid) in known
        ]
        if rows:
            statement = insert(table)
            conn.execute(
                statement.on_conflict_do_update(
                    index_elements=[table.c.highlight_id],
                    set_={"speaker": statement.excluded.speaker, "speakers": statement.excluded.speakers},
                ),
                rows,
            )
        conn.execute(text(f'GRANT SELECT ON "{names.cortico}".highlight_speaker TO "{names.app_role}"'))
    rebuild_views(admin_engine)
    return {"loaded": len(rows), "skipped": len(data.get("highlights") or {}) - len(rows)}


def _cortico_highlights(admin_engine: Engine) -> list[tuple[int, str]]:
    with admin_engine.connect() as conn:
        rows = conn.execute(text(f'SELECT id, text FROM "{_names().cortico}".highlight ORDER BY id'))
        return [(int(r.id), r.text) for r in rows]


def estimate_highlight_tokens(admin_engine: Engine) -> dict:
    rows = _cortico_highlights(admin_engine)
    tokens = sum(embeddings._estimate_tokens(t) for _, t in rows)
    return {
        "highlights": len(rows),
        "est_tokens": tokens,
        "est_usd": tokens * get_config().embeddings.usd_per_million_tokens / 1_000_000,
    }


def embed_highlights(admin_engine: Engine, client: embeddings.EmbeddingClient) -> int:
    """Embeds every loaded highlight and replaces the shared "highlights" vectors. Paid.
    Returns the tokens used."""
    from sqlalchemy.dialects.postgresql import insert

    rows = _cortico_highlights(admin_engine)
    batch_size = get_config().embeddings.batch_size
    vectors: list[list[float]] = []
    tokens = 0
    for start in range(0, len(rows), batch_size):
        batch_vectors, batch_tokens = client.embed([t for _, t in rows[start : start + batch_size]])
        vectors.extend(batch_vectors)
        tokens += batch_tokens
    if not rows:
        return 0
    matrix = np.ascontiguousarray(embeddings._normalise(vectors), dtype=np.float32)
    values = {
        "kind": "highlights",
        "ids": [hid for hid, _ in rows],
        "vectors": matrix.tobytes(),
        "dim": int(matrix.shape[1]),
        "updated_at": _now(),
    }
    statement = insert(EmbeddingBlob.__table__).values(**values)
    statement = statement.on_conflict_do_update(index_elements=["kind"], set_={k: v for k, v in values.items() if k != "kind"})
    with admin_engine.begin() as conn:
        conn.execution_options(schema_translate_map=_names().schema_map(_names().cortico)).execute(statement)
    return tokens


# Tester workspaces.


def _create_views(conn: Connection, schema: str, tester_id: int) -> None:
    names = _names()
    c, a, s = names.cortico, names.admin, check_schema_name(schema)
    # Added after the first deployments, so a database loaded before it may lack the table.
    # Plain SQL: execution_options would change this connection's schema map for the caller too.
    conn.execute(
        text(
            f'CREATE TABLE IF NOT EXISTS "{c}".highlight_speaker '
            "(highlight_id INTEGER PRIMARY KEY, speaker VARCHAR, speakers VARCHAR)"
        )
    )
    views = {
        "highlight": (
            f'SELECT h.* FROM "{c}".highlight h JOIN "{a}".tester_highlight th '
            f"ON th.highlight_id = h.id AND th.tester_id = {int(tester_id)}"
        ),
        "conversation": f'SELECT c.* FROM "{c}".conversation c WHERE c.id IN (SELECT conversation_id FROM "{s}".highlight)',
        "project": f'SELECT p.* FROM "{c}".project p WHERE p.id IN (SELECT project_id FROM "{s}".conversation)',
        "snippet": f'SELECT sn.* FROM "{c}".snippet sn WHERE sn.conversation_id IN (SELECT id FROM "{s}".conversation)',
        "highlight_speaker": (
            f'SELECT hs.* FROM "{c}".highlight_speaker hs WHERE hs.highlight_id IN (SELECT id FROM "{s}".highlight)'
        ),
        # guidequestion has no conversation column to limit it by.
        "guidequestion": f'SELECT g.* FROM "{c}".guidequestion g',
    }
    for name in CORTICO_VIEWS:
        conn.execute(text(f'CREATE OR REPLACE VIEW "{s}"."{name}" AS {views[name]}'))


def _grant_workspace(conn: Connection, schema: str) -> None:
    role, s = _names().app_role, check_schema_name(schema)
    conn.execute(text(f'GRANT USAGE ON SCHEMA "{s}" TO "{role}"'))
    tables = ", ".join(f'"{s}"."{t.name}"' for t in Base.metadata.sorted_tables)
    # No DELETE: rows in the tagging tables are never deleted.
    conn.execute(text(f'GRANT SELECT, INSERT, UPDATE ON {tables} TO "{role}"'))
    conn.execute(text(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{s}" TO "{role}"'))
    views = ", ".join(f'"{s}"."{v}"' for v in CORTICO_VIEWS)
    conn.execute(text(f'GRANT SELECT ON {views} TO "{role}"'))


def _create_tables(conn: Connection, schema: str) -> None:
    Base.metadata.create_all(conn.execution_options(schema_translate_map=_names().schema_map(check_schema_name(schema))))


def _checked_marks(admin_engine: Engine, marks_in: Iterable[dict] | None) -> list[int]:
    ids: list[int] = []
    for mark in marks_in or []:
        kind = mark.get("kind", marks.FACILITATOR)
        if kind != marks.FACILITATOR:
            raise ValueError(f"only facilitator marks can be preset, not {kind!r}")
        ids.append(int(mark["highlight_id"]))
    known = {hid for hid, _ in _cortico_highlights(admin_engine)}
    unknown = sorted(set(ids) - known)
    if unknown:
        raise ValueError(f"marks name highlights that aren't loaded: {unknown}")
    return ids


def add_tester(
    admin_engine: Engine,
    label: str,
    codebook: dict,
    marks_in: list[dict] | None,
    source_file: str = "admin.py add-tester",
    embed_client: embeddings.EmbeddingClient | None = None,
) -> tuple[Tester, str]:
    """Creates a tester's workspace in one transaction and returns the tester and the plain
    access code, which is stored only as a hash. With embed_client, then embeds the imported
    codes' queries (paid), so find-more works; without it they stay stale until
    embed_tester_codes."""
    names = _names()
    schema = schema_for_label(label)
    facilitator_ids = _checked_marks(admin_engine, marks_in)
    with _admin_session(admin_engine) as db:
        taken = db.scalars(select(Tester.label).where((Tester.label == label) | (Tester.schema_name == schema))).first()
    if taken is not None:
        raise ValueError(f"tester {taken!r} already uses the label or schema {schema}")
    code = _new_code()
    with admin_engine.begin() as conn:
        row = conn.execute(
            text(
                f'INSERT INTO "{names.admin}".tester (label, schema_name, code_hash, created_at) '
                "VALUES (:label, :schema, :hash, now()) RETURNING id, created_at"
            ),
            {"label": label, "schema": schema, "hash": hash_code(code)},
        ).one()
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        _create_tables(conn, schema)
        conn.execute(
            text(
                f'INSERT INTO "{names.admin}".tester_highlight (tester_id, highlight_id) '
                f'SELECT :tid, id FROM "{names.cortico}".highlight'
            ),
            {"tid": row.id},
        )
        _create_views(conn, schema, row.id)
        _grant_workspace(conn, schema)
        _rebuild_combined(conn)
        with use_schema(schema):
            db_t = TaggingSession(bind=conn, join_transaction_mode="create_savepoint")
            try:
                codebook_import.import_reconciled(db_t, codebook, source_file)
                marks.write(db_t, marks.FACILITATOR, facilitator_ids, True)
                db_t.commit()
            finally:
                db_t.close()
    tester = Tester(id=row.id, label=label, schema_name=schema, code_hash=hash_code(code), created_at=row.created_at)
    if embed_client is not None:
        embed_tester_codes(admin_engine, label, embed_client)
    return tester, code


def _schema_of(admin_engine: Engine, label: str) -> str:
    with _admin_session(admin_engine) as db:
        schema = db.scalars(select(Tester.schema_name).where(Tester.label == label)).first()
    if schema is None:
        raise LookupError(f"no tester labelled {label!r}")
    return check_schema_name(schema)


def estimate_tester_code_tokens(admin_engine: Engine, label: str) -> dict:
    """The tester's stale codes (active codes of their current codebook with no current query
    vector) and the tokens embedding them would take."""
    schema = _schema_of(admin_engine, label)
    with use_schema(schema), embeddings.stored_through(admin_engine), TaggingSession(bind=admin_engine) as db_t:
        stale = embeddings._stale_codes(db_t)
        tokens = sum(embeddings._estimate_tokens(t) for t in embeddings._code_texts(db_t, stale))
    return {
        "stale_codes": len(stale),
        "est_tokens": tokens,
        "est_usd": tokens * get_config().embeddings.usd_per_million_tokens / 1_000_000,
    }


def embed_tester_codes(admin_engine: Engine, label: str, client: embeddings.EmbeddingClient) -> dict:
    """Embeds the queries of the tester's stale codes into their schema (paid). Returns
    {codes, tokens}."""
    schema = _schema_of(admin_engine, label)
    with use_schema(schema), embeddings.stored_through(admin_engine), TaggingSession(bind=admin_engine) as db_t:
        code_ids = sorted(embeddings.stale_code_ids(db_t))
        tokens = embeddings.embed_codes(db_t, client, code_ids)
    return {"codes": len(code_ids), "tokens": tokens}


def find_tester(engine: Engine, code: str) -> Tester | None:
    """The active tester holding this access code."""
    with _admin_session(engine) as db:
        tester = db.scalars(
            select(Tester).where(Tester.code_hash == hash_code(code), Tester.disabled_at.is_(None))
        ).first()
        if tester is not None:
            db.expunge(tester)
        return tester


def find_tester_by_id(engine: Engine, tester_id: int) -> Tester | None:
    """The tester with this id, unless disabled."""
    with _admin_session(engine) as db:
        tester = db.scalars(select(Tester).where(Tester.id == tester_id, Tester.disabled_at.is_(None))).first()
        if tester is not None:
            db.expunge(tester)
        return tester


def active_tester_schemas(engine: Engine) -> list[str]:
    with _admin_session(engine) as db:
        schemas = db.scalars(select(Tester.schema_name).where(Tester.disabled_at.is_(None)).order_by(Tester.id))
        return [check_schema_name(s) for s in schemas]


def _testers(conn: Connection) -> list[tuple[int, str]]:
    rows = conn.execute(text(f'SELECT id, schema_name FROM "{_names().admin}".tester ORDER BY id'))
    return [(int(r.id), check_schema_name(r.schema_name)) for r in rows]


def _update_tester(admin_engine: Engine, label: str, values: dict) -> None:
    with _admin_session(admin_engine) as db:
        result = db.execute(update(Tester).where(Tester.label == label).values(**values))
        if result.rowcount == 0:
            raise LookupError(f"no tester labelled {label!r}")
        db.commit()


def disable_tester(admin_engine: Engine, label: str) -> None:
    with _admin_session(admin_engine) as db:
        tester = db.scalars(select(Tester).where(Tester.label == label)).first()
    if tester is None:
        raise LookupError(f"no tester labelled {label!r}")
    if tester.disabled_at is None:
        _update_tester(admin_engine, label, {"disabled_at": _now()})


def new_code(admin_engine: Engine, label: str) -> str:
    """Replaces a tester's access code; the old one stops working."""
    code = _new_code()
    _update_tester(admin_engine, label, {"code_hash": hash_code(code)})
    return code


def migrate(admin_engine: Engine) -> None:
    """Adds missing tagging tables to every tester schema, disabled ones included."""
    with admin_engine.begin() as conn:
        for _, schema in _testers(conn):
            _create_tables(conn, schema)
            _grant_workspace(conn, schema)


def rebuild_views(admin_engine: Engine) -> None:
    with admin_engine.begin() as conn:
        for tester_id, schema in _testers(conn):
            _create_views(conn, schema, tester_id)
            _grant_workspace(conn, schema)
        _rebuild_combined(conn)


def tester_usage(admin_engine: Engine) -> list[dict]:
    """Every tester, disabled ones included, oldest first: their admin row plus
    usage.workspace_usage of their schema."""
    with _admin_session(admin_engine) as db:
        testers = list(db.scalars(select(Tester).order_by(Tester.id)))
    report = []
    for tester in testers:
        with use_schema(tester.schema_name), TaggingSession(bind=admin_engine) as db_t:
            stats = usage.workspace_usage(db_t)
        report.append(
            {
                "label": tester.label,
                "schema": tester.schema_name,
                "created_at": tester.created_at,
                "disabled_at": tester.disabled_at,
                **stats,
            }
        )
    return report


# The researcher's combined view of every tester's human judgments.

COMBINED_VIEW = "all_judgments"
COMBINED_COLUMNS = (
    ("tester_label", "text"),
    ("highlight_id", "integer"),
    ("highlight_text", "text"),
    ("code_origin_id", "text"),
    ("code_name", "text"),
    ("verdict", "text"),
    ("edge_case", "boolean"),
    ("facilitator", "boolean"),
    ("judged_at", "timestamp"),
    ("cortico_codes", "text"),
)


def _combined_branch(tester_id: int, schema: str) -> str:
    names = _names()
    a, c, s = names.admin, names.cortico, check_schema_name(schema)
    # Newest by id, as judgments.latest_by_pair and marks._current pick the current row.
    values = {
        "tester_label": "t.label",
        "highlight_id": "j.highlight_id",
        "highlight_text": "h.text",
        "code_origin_id": "k.origin_id",
        "code_name": "k.name",
        "verdict": "j.status",
        "edge_case": "coalesce(e.active, false)",
        "facilitator": "coalesce(f.active, false)",
        "judged_at": "j.created_at",
        "cortico_codes": "cc.codes",
    }
    columns = ", ".join(f"({values[name]})::{kind} AS {name}" for name, kind in COMBINED_COLUMNS)
    return (
        f"SELECT {columns} FROM ("
        f'SELECT DISTINCT ON (code_id, highlight_id) * FROM "{s}".coding '
        "WHERE NOT is_ai_generated ORDER BY code_id, highlight_id, id DESC) j "
        f'JOIN "{s}".code k ON k.id = j.code_id '
        f'JOIN "{a}".tester t ON t.id = {int(tester_id)} '
        f'LEFT JOIN "{c}".highlight h ON h.id = j.highlight_id '
        f'LEFT JOIN (SELECT DISTINCT ON (code_id, highlight_id) code_id, highlight_id, active FROM "{s}".highlight_mark '
        "WHERE kind = 'edge_case' ORDER BY code_id, highlight_id, id DESC) e "
        "ON e.code_id = j.code_id AND e.highlight_id = j.highlight_id "
        f'LEFT JOIN (SELECT DISTINCT ON (highlight_id) highlight_id, active FROM "{s}".highlight_mark '
        "WHERE kind = 'facilitator' ORDER BY highlight_id, id DESC) f ON f.highlight_id = j.highlight_id "
        "LEFT JOIN (SELECT highlight_id, string_agg(code_name, E'\\n' ORDER BY code_name) AS codes "
        f'FROM "{c}".cortico_code GROUP BY highlight_id) cc ON cc.highlight_id = j.highlight_id'
    )


def _rebuild_combined(conn: Connection) -> None:
    branches = [_combined_branch(tid, schema) for tid, schema in _testers(conn)]
    if not branches:
        empty = ", ".join(f"NULL::{kind} AS {name}" for name, kind in COMBINED_COLUMNS)
        branches = [f"SELECT {empty} WHERE false"]
    # Owned by the admin role and never granted to the app role: testers don't read it.
    conn.execute(text(f'CREATE OR REPLACE VIEW "{_names().admin}".{COMBINED_VIEW} AS ' + " UNION ALL ".join(branches)))


def rebuild_combined_view(admin_engine: Engine) -> None:
    with admin_engine.begin() as conn:
        _rebuild_combined(conn)


# A spreadsheet runs a cell starting with one of these as a formula.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: object) -> object:
    if isinstance(value, str) and value.startswith(_FORMULA_STARTS):
        return "'" + value
    return value


def export_judgments(admin_engine: Engine, out: Path) -> int:
    """Rebuilds the combined view, then writes it as UTF-8 CSV with a header row; returns the
    row count. Text cells that a spreadsheet would read as a formula get a leading '."""
    rebuild_combined_view(admin_engine)
    with admin_engine.connect() as conn:
        result = conn.execute(
            text(
                f'SELECT * FROM "{_names().admin}".{COMBINED_VIEW} '
                "ORDER BY highlight_id, code_origin_id, tester_label"
            )
        )
        rows = result.all()
        header = list(result.keys())
    with Path(out).open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows([_csv_cell(v) for v in row] for row in rows)
    return len(rows)
