"""Fetch who speaks in each highlight of a Cortico highlights export, from Cortico's V2 API
(one GET /v2/highlights/{id}/transcript per highlight, about 2 a second), and write a speakers
file for `admin.py load-speakers`. Free, but it uses your Cortico key: CORTICO_API_KEY from the
environment, else Tagging/.env. The key is never printed.

  .venv/bin/python scripts/fetch_speakers.py ../data/cortico/project_231_highlights.json --dry-run
  .venv/bin/python scripts/fetch_speakers.py ../data/cortico/project_231_highlights.json

Writes ../data/cortico/project_<id>_speakers.json (or --out) every 50 highlights; a re-run
with the same --out keeps what it has and asks only for the rest.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services import speakers  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("export", help="the highlights export load-cortico read")
    parser.add_argument("--out", help="speakers file (default: next to the export)")
    parser.add_argument("--dry-run", action="store_true", help="count the requests; call nothing")
    args = parser.parse_args()

    export_path = Path(args.export)
    export = json.loads(export_path.read_text())
    out = Path(args.out) if args.out else export_path.with_name(f"project_{export.get('project_id')}_speakers.json")
    existing = json.loads(out.read_text()) if out.exists() else None
    ids = speakers.highlight_ids(export)
    have = set((existing or {}).get("highlights") or {}) | {str(h) for h in (existing or {}).get("missing") or []}
    todo = [h for h in ids if str(h) not in have]
    minutes = len(todo) * speakers.MIN_INTERVAL_SECONDS / 60
    print(f"{len(ids)} highlights; {len(ids) - len(todo)} already in {out}; {len(todo)} requests (about {minutes:.0f} min).")
    if args.dry_run:
        return 0
    try:
        client = speakers.HttpTranscriptClient(speakers.read_key([ROOT.parent / ".env"]))

        def checkpoint(result: dict, done: int, total: int) -> None:
            out.write_text(json.dumps(result, indent=1))
            print(f"  {done} of {total}", flush=True)

        result = speakers.fetch(export, client, existing, checkpoint=checkpoint)
    except speakers.SpeakerFetchError as exc:
        print(f"Error: {exc}. What was fetched so far is in {out}; run again to continue.", file=sys.stderr)
        return 1
    out.write_text(json.dumps(result, indent=1))
    named = sum(1 for v in result["highlights"].values() if v["speaker"])
    print(f"Wrote {out}: {named} of {len(ids)} highlights have a speaker; {len(result['missing'])} not found in Cortico.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
