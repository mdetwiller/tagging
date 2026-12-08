from __future__ import annotations

import os

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from .config import get_config
from .tenant import check_schema_name, current_schema

config = get_config()


def _postgres_engine(url: str):
    pool = config.hosted_settings
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool.pool_size,
        max_overflow=pool.pool_max_overflow,
        pool_timeout=pool.pool_timeout_seconds,
    )


if config.hosted:
    # Shared with tagging_engine below, so the whole app stays within one pool's limit.
    cortico_engine = _postgres_engine(config.database_url)
else:
    # mode=ro&immutable=1 makes SQLite itself refuse writes to the snapshot; query_only is a
    # second guard. Never add() or commit() through CorticoSession.
    cortico_engine = create_engine(
        f"sqlite:///file:{config.cortico_db_abspath}?mode=ro&immutable=1&uri=true",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(cortico_engine, "connect")
    def _enforce_query_only(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA query_only = ON;")


CorticoSession = sessionmaker(bind=cortico_engine, autoflush=False, autocommit=False)
CorticoBase = declarative_base()

# TAGGING_TEST_PG_URL is for tests only and never makes the app hosted.
_tagging_pg_url = config.database_url or os.environ.get("TAGGING_TEST_PG_URL") or None

if config.hosted:
    tagging_engine = cortico_engine
elif _tagging_pg_url:
    tagging_engine = _postgres_engine(_tagging_pg_url)
else:
    tagging_engine = create_engine(
        f"sqlite:///{config.tagging_db_abspath}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(tagging_engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys = ON;")


TaggingSession = sessionmaker(bind=tagging_engine, autoflush=False, autocommit=False)
Base = declarative_base()


def pg_test_schema() -> str | None:
    """The Postgres schema the test suite runs in (TAGGING_TEST_PG_SCHEMA), else None."""
    schema = os.environ.get("TAGGING_TEST_PG_SCHEMA") if _tagging_pg_url else None
    return check_schema_name(schema) if schema else None


def set_search_path(connection, schema: str) -> None:
    # SET LOCAL only: a plain SET would outlive the transaction on a pooled connection.
    connection.execute(text(f'SET LOCAL search_path TO "{check_schema_name(schema)}", public'))


def _tester_schema() -> str | None:
    """The current tester schema; in hosted mode a session must never fall back to `public`."""
    schema = current_schema.get()
    if schema is None and get_config().hosted:
        raise RuntimeError("no tester schema is set for this hosted session")
    return schema


def _is_postgres(connection) -> bool:
    return connection.dialect.name == "postgresql"


@event.listens_for(TaggingSession, "after_begin")
def _tagging_search_path(_session, _transaction, connection):
    schema = _tester_schema()
    if not _is_postgres(connection):
        return
    schema = schema or pg_test_schema()
    if schema:
        set_search_path(connection, schema)


@event.listens_for(CorticoSession, "after_begin")
def _cortico_search_path(_session, _transaction, connection):
    schema = _tester_schema()
    if schema and _is_postgres(connection):
        set_search_path(connection, schema)
        connection.execute(text("SET LOCAL transaction_read_only = on"))


def create_tagging_tables() -> None:
    with tagging_engine.begin() as connection:
        schema = pg_test_schema()
        if schema:
            set_search_path(connection, schema)
        Base.metadata.create_all(bind=connection)


def get_cortico_db():
    db: Session = CorticoSession()
    try:
        yield db
    finally:
        db.close()


def get_tagging_db():
    db: Session = TaggingSession()
    try:
        yield db
    finally:
        db.close()
