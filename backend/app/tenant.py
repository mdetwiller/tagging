from __future__ import annotations

import contextvars
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

SCHEMA_NAME = re.compile(r"^t_[a-z0-9_]{1,40}$")

# The tester schema every session opened in this context runs in; None in local mode.
current_schema: ContextVar[str | None] = ContextVar("current_schema", default=None)


def check_schema_name(schema: str) -> str:
    """The name, if it is safe to put double-quoted into SQL; ValueError otherwise."""
    if not SCHEMA_NAME.match(schema):
        raise ValueError(f"invalid schema name: {schema!r}")
    return schema


@contextmanager
def use_schema(schema: str) -> Iterator[None]:
    token = current_schema.set(check_schema_name(schema))
    try:
        yield
    finally:
        current_schema.reset(token)


def tenant_key() -> str:
    """Keys in-memory run state, so each tester's runs are separate."""
    return current_schema.get() or "local"


def start_thread(target: Callable[..., object], *, name: str, args: tuple = ()) -> threading.Thread:
    """Starts a daemon thread that runs in a copy of the caller's context, so its sessions open
    in the caller's tester schema."""
    context = contextvars.copy_context()
    thread = threading.Thread(target=context.run, args=(target, *args), daemon=True, name=name)
    thread.start()
    return thread
