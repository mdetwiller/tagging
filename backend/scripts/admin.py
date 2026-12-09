"""The researcher's tools for the hosted database. Connects with ADMIN_DATABASE_URL (a role that
can create schemas and roles); setup-db also needs APP_DB_PASSWORD, the password it gives the
app's role. Both are read from the environment only.

  .venv/bin/python scripts/admin.py setup-db
  .venv/bin/python scripts/admin.py load-cortico ../data/cortico/project_231_highlights.json
  .venv/bin/python scripts/admin.py load-speakers ../data/cortico/project_231_speakers.json
  .venv/bin/python scripts/admin.py embed-highlights            # estimate only
  .venv/bin/python scripts/admin.py embed-highlights --confirm  # paid OpenAI call
  .venv/bin/python scripts/admin.py add-tester --label "Tester A" --codebook FILE [--marks FILE] [--no-embed]
  .venv/bin/python scripts/admin.py embed-codes --label "Tester A"  # paid; re-embeds stale codes
  .venv/bin/python scripts/admin.py disable-tester --label "Tester A"
  .venv/bin/python scripts/admin.py new-code --label "Tester A"   # sign-ins already made stay valid
  .venv/bin/python scripts/admin.py migrate
  .venv/bin/python scripts/admin.py rebuild-views
  .venv/bin/python scripts/admin.py export-judgments --out FILE
  .venv/bin/python scripts/admin.py usage [--sessions N]   # each tester's progress and active time

--marks is a JSON list of {"highlight_id": <id>} (facilitator turns, preset in the workspace).
add-tester embeds the imported codes' queries (paid, a few thousand tokens; it prints the
estimate first) unless --no-embed is given.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine  # noqa: E402

from app.models_admin import APP_ROLE  # noqa: E402
from app.services import embeddings, workspaces  # noqa: E402


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"{name} is not set in the environment.")
    return value


def _engine():
    return create_engine(_env("ADMIN_DATABASE_URL"), pool_pre_ping=True)


def _read_json(path: str):
    return json.loads(Path(path).read_text())


def load_speakers(args) -> None:
    counts = workspaces.load_speakers(_engine(), _read_json(args.file))
    print(
        f"Loaded speakers for {counts['loaded']} highlights ({counts['skipped']} in the file aren't loaded); "
        "every tester's views are rebuilt."
    )


def setup_db(args) -> None:
    workspaces.setup_database(_engine(), APP_ROLE, _env("APP_DB_PASSWORD"))
    print(f"Schemas admin and cortico and role {APP_ROLE} are ready.")


def load_cortico(args) -> None:
    counts = workspaces.load_cortico(_engine(), _read_json(args.file))
    print(
        f"Added {counts['highlights']} highlights, {counts['conversations']} conversations "
        f"and {counts['codes']} Cortico codings."
    )


def embed_highlights(args) -> None:
    engine = _engine()
    estimate = workspaces.estimate_highlight_tokens(engine)
    print(
        f"{estimate['highlights']} highlights, about {estimate['est_tokens']:,} tokens "
        f"(about ${estimate['est_usd']:.4f})."
    )
    if not args.confirm:
        print("Nothing embedded. Run again with --confirm to make the paid call.")
        return
    tokens = workspaces.embed_highlights(engine, embeddings.OpenAIEmbeddingClient())
    print(f"Embedded {estimate['highlights']} highlights with {tokens:,} tokens. Restart the backend to load them.")


def _embed_codes(engine, label: str) -> None:
    estimate = workspaces.estimate_tester_code_tokens(engine, label)
    if not estimate["stale_codes"]:
        print(f"Every code of {label!r} already has a current query embedding.")
        return
    print(
        f"Embedding {estimate['stale_codes']} code queries for {label!r}: about "
        f"{estimate['est_tokens']:,} tokens (about ${estimate['est_usd']:.4f})."
    )
    done = workspaces.embed_tester_codes(engine, label, embeddings.OpenAIEmbeddingClient())
    print(f"Embedded {done['codes']} code queries with {done['tokens']:,} tokens.")


def add_tester(args) -> None:
    marks = _read_json(args.marks) if args.marks else None
    engine = _engine()
    # The workspace is created without embedding, so its access code is printed even if the
    # paid embedding call then fails.
    tester, code = workspaces.add_tester(
        engine, args.label, _read_json(args.codebook), marks, source_file=Path(args.codebook).name
    )
    print(f"Tester {tester.label!r} is in schema {tester.schema_name}.")
    print(f"Access code (shown once; only its hash is kept): {code}")
    retry = f'scripts/admin.py embed-codes --label "{tester.label}"'
    if args.no_embed:
        print(f"Codes not embedded, so Find more refuses them until you run {retry}.")
        return
    try:
        _embed_codes(engine, tester.label)
    except Exception as exc:  # noqa: BLE001  the tester exists; only the embedding failed
        raise SystemExit(f"Embedding the codes failed ({type(exc).__name__}: {exc}). Run {retry} to retry.") from None


def embed_codes(args) -> None:
    _embed_codes(_engine(), args.label)


def disable_tester(args) -> None:
    workspaces.disable_tester(_engine(), args.label)
    print(f"Tester {args.label!r} is disabled; their code no longer works.")


def new_code(args) -> None:
    code = workspaces.new_code(_engine(), args.label)
    print(f"New access code for {args.label!r} (shown once; the old one no longer works): {code}")


def migrate(args) -> None:
    workspaces.migrate(_engine())
    print("Every tester schema has the current tagging tables.")


def rebuild_views(args) -> None:
    workspaces.rebuild_views(_engine())
    print("Every tester's Cortico views and the combined judgments view are rebuilt.")


def export_judgments(args) -> None:
    rows = workspaces.export_judgments(_engine(), Path(args.out))
    print(f"Wrote {rows} rows to {args.out}.")


def _when(value) -> str:
    """A stored time (naive UTC, or aware) in this machine's local time zone."""
    if value is None:
        return "never"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone().strftime("%Y-%m-%d %H:%M %Z")


def _duration(seconds: int) -> str:
    minutes = round(seconds / 60)
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def usage(args) -> None:
    for t in workspaces.tester_usage(_engine()):
        status = f", disabled {_when(t['disabled_at'])}" if t["disabled_at"] else ""
        print(f"{t['label']} ({t['schema']}), added {_when(t['created_at'])}{status}")
        print(f"  Judged: {t['judged']} highlight-code pairs ({t['verdicts']} verdicts), last {_when(t['last_verdict_at'])}")
        finished = _when(t["finished_all_at"]) if t["finished_all_at"] else "not yet"
        print(f"  Codes complete: {t['codes_complete']} of {t['codes']}; all finished: {finished}")
        sessions = t["sessions"]
        print(
            f"  Active time: {_duration(t['active_seconds'])} over {len(sessions)} session{'' if len(sessions) == 1 else 's'}; "
            f"last seen {_when(t['last_seen_at'])}"
        )
        print(f"  Jev runs: {t['jev_runs']}; notes: {t['notes']}")
        for s in sessions[-args.sessions :] if args.sessions else []:
            print(f"    {_when(s['start'])} to {_when(s['end'])}, active {_duration(s['active_seconds'])}")
        print()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup-db").set_defaults(run=setup_db)
    p = sub.add_parser("load-cortico")
    p.add_argument("file")
    p.set_defaults(run=load_cortico)
    p = sub.add_parser("load-speakers")
    p.add_argument("file")
    p.set_defaults(run=load_speakers)
    p = sub.add_parser("embed-highlights")
    p.add_argument("--confirm", action="store_true", help="make the paid OpenAI call")
    p.set_defaults(run=embed_highlights)
    p = sub.add_parser("add-tester")
    p.add_argument("--label", required=True)
    p.add_argument("--codebook", required=True)
    p.add_argument("--marks")
    p.add_argument("--no-embed", action="store_true", help="skip the paid embedding of the codes")
    p.set_defaults(run=add_tester)
    for name, run in (("disable-tester", disable_tester), ("new-code", new_code), ("embed-codes", embed_codes)):
        p = sub.add_parser(name)
        p.add_argument("--label", required=True)
        p.set_defaults(run=run)
    sub.add_parser("migrate").set_defaults(run=migrate)
    sub.add_parser("rebuild-views").set_defaults(run=rebuild_views)
    p = sub.add_parser("export-judgments")
    p.add_argument("--out", required=True)
    p.set_defaults(run=export_judgments)
    p = sub.add_parser("usage")
    p.add_argument("--sessions", type=int, default=10, help="most recent sessions to list per tester (0 for none)")
    p.set_defaults(run=usage)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ValueError, LookupError, workspaces.RoleSetupError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
