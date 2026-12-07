from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String
from sqlalchemy.orm import declarative_base

ADMIN_SCHEMA = "admin"
CORTICO_SCHEMA = "cortico"
# The database role the hosted app connects as.
APP_ROLE = "tagging_app"

_SHARED_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")

AdminBase = declarative_base()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _checked(name: str) -> str:
    if not _SHARED_NAME.match(name):
        raise ValueError(f"invalid schema name: {name!r}")
    return name


@dataclass(frozen=True)
class SharedNames:
    """The shared schemas' and the app role's real names; tests swap in unique stand-ins,
    because Postgres roles are cluster-wide."""

    admin: str = ADMIN_SCHEMA
    cortico: str = CORTICO_SCHEMA
    app_role: str = APP_ROLE

    def __post_init__(self) -> None:
        for name in (self.admin, self.cortico, self.app_role):
            _checked(name)

    def schema_map(self, unqualified: str) -> dict:
        """A schema_translate_map sending tables without a schema to `unqualified`. Every map
        has the same keys, because SQLAlchemy's compiled cache refuses a map that gains or
        loses the None key between uses."""
        return {None: unqualified, ADMIN_SCHEMA: self.admin, CORTICO_SCHEMA: self.cortico}


class Tester(AdminBase):
    """Never deleted; disabling sets disabled_at."""

    __tablename__ = "tester"
    __table_args__ = {"schema": ADMIN_SCHEMA}

    id = Column(Integer, primary_key=True)
    label = Column(String, nullable=False, unique=True)
    schema_name = Column(String, nullable=False, unique=True)
    code_hash = Column(String, nullable=False, unique=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    disabled_at = Column(DateTime(timezone=True))


class TesterHighlight(AdminBase):
    __tablename__ = "tester_highlight"
    __table_args__ = {"schema": ADMIN_SCHEMA}

    tester_id = Column(Integer, primary_key=True)
    highlight_id = Column(Integer, primary_key=True)


class CorticoCode(AdminBase):
    """Cortico's own codings of a highlight, for the researcher's combined view only."""

    __tablename__ = "cortico_code"
    __table_args__ = {"schema": CORTICO_SCHEMA}

    highlight_id = Column(Integer, primary_key=True)
    code_name = Column(String, primary_key=True)
