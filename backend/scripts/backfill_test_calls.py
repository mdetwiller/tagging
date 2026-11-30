"""Write a Jev test's answers as the code's latest AI calls, for proposals accepted before
accepting did that itself. Each proposal must have been accepted unedited with every proposed
part, have a finished test, and its code must still read as accepted.

  .venv/bin/python scripts/backfill_test_calls.py 11 --dry-run
  .venv/bin/python scripts/backfill_test_calls.py 11
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import TaggingSession  # noqa: E402
from app.models import Code  # noqa: E402
from app.services import drift, judgments  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("proposal_ids", nargs="+", type=int)
    parser.add_argument("--dry-run", action="store_true", help="report what would be written; write nothing")
    args = parser.parse_args()

    failed = False
    with TaggingSession() as db:
        for pid in args.proposal_ids:
            try:
                proposal = drift.get_proposal(db, pid)
                code = db.get(Code, proposal.code_id)
                before = judgments.agreement(db, code.id)
                written = drift.backfill_test_calls(db, pid, dry_run=args.dry_run)
            except (drift.ProposalNotFound, drift.DecisionConflict) as exc:
                print(f"Proposal {pid}: skipped. {exc}")
                failed = True
                continue
            after = (proposal.score_summary or {}).get("after") or {}
            verb = "would write" if args.dry_run else "wrote"
            print(
                f"Proposal {pid} ({code.name}): {verb} {written} AI calls. Agreement "
                f"{_pct(before)} on n={before['n']} becomes {_pct(after)} on n={after.get('n')}."
            )
            if not args.dry_run:
                now = judgments.agreement(db, code.id)
                print(f"  Agreement now: {_pct(now)} on n={now['n']}.")
    return 1 if failed else 0


def _pct(stats: dict) -> str:
    p = stats.get("percent_match")
    return "-" if p is None else f"{round(p * 100)}%"


if __name__ == "__main__":
    raise SystemExit(main())
