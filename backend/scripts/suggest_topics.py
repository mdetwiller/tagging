"""Suggest a topic codebook from every snapshot highlight (paid OpenAI calls).

  .venv/bin/python scripts/suggest_topics.py --write-questions questions.txt  # pre-fill the guide questions to edit
  .venv/bin/python scripts/suggest_topics.py --dry-run [--questions questions.txt]
  .venv/bin/python scripts/suggest_topics.py --probe        # one tiny call to each model
  .venv/bin/python scripts/suggest_topics.py [--questions questions.txt] [--run-id ID] [--limit N]

A full run writes data/topics/<run-id>/topic_codebook.json; import it with the setup
panel's codebook upload. Read-pass labels are cached under data/topics/read_cache/, so a
re-run with the same questions and settings only repeats the merge.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_config  # noqa: E402
from app.db import CorticoSession, TaggingSession  # noqa: E402
from app.services import topics  # noqa: E402


def _questions(path: str | None, cortico) -> list[str]:
    if not path:
        return topics.default_questions(cortico)
    return [line.strip() for line in Path(path).read_text().splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--questions", help="guide questions, one per line (default: the snapshot's guidequestion table)")
    parser.add_argument("--write-questions", metavar="FILE", help="write the snapshot's guide questions to FILE and stop")
    parser.add_argument("--dry-run", action="store_true", help="count highlights and estimate tokens; no calls")
    parser.add_argument("--probe", action="store_true", help="send one tiny request to each configured model")
    parser.add_argument("--run-id", help="name of the output folder under data/topics/")
    parser.add_argument("--limit", type=int, help="only the first N highlights (for a cheap trial)")
    args = parser.parse_args()
    cfg = get_config().topics

    with CorticoSession() as cortico, TaggingSession() as tagging:
        if args.write_questions:
            Path(args.write_questions).write_text("\n".join(topics.default_questions(cortico)) + "\n")
            print(f"Wrote {args.write_questions}. Edit it, then pass it with --questions.")
            return 0
        questions = _questions(args.questions, cortico)

        if args.dry_run:
            items = topics.load_items(cortico, tagging, cfg)
            if args.limit:
                items = items[: args.limit]
            est = topics.estimate(items, questions, cfg)
            no_prev = sum(1 for i in items if i.previous is None)
            no_next = sum(1 for i in items if i.next is None)
            print(f"Guide questions: {len(questions)}")
            print(f"Highlights to read: {est['highlights']} ({no_prev} with no previous turn, {no_next} with no next turn)")
            print(f"Read calls: {est['read_calls']} to {cfg.read_model} ({cfg.read_reasoning_effort or 'default'} effort)")
            print(f"Read-pass input: about {est['read_input_tokens']:,} tokens, before any cached labels")
            print(f"Merge: {cfg.merge_model} ({cfg.merge_reasoning_effort or 'default'} effort), into {cfg.min_topics}-{cfg.max_topics} topics")
            return 0

        client = topics.OpenAITopicsClient()
        if args.probe:
            schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
            for model, effort in ((cfg.read_model, cfg.read_reasoning_effort), (cfg.merge_model, cfg.merge_reasoning_effort)):
                try:
                    out, i, o = client.call(model, effort, 'Reply with {"ok": true}.', schema, "probe")
                    print(f"{model}: OK {out} ({i} input, {o} output tokens)")
                except Exception as exc:  # report and keep probing the other model
                    print(f"{model}: FAILED {type(exc).__name__}: {exc}")
            return 0

        def progress(done: int, total: int) -> None:
            if done == total or done % 10 == 0:
                print(f"  read pass: {done}/{total} batches", flush=True)

        try:
            result = topics.run(cortico, tagging, client, questions, run_id=args.run_id, limit=args.limit, progress=progress)
        except topics.TopicCountError as exc:
            print(f"STOPPED: {exc}")
            return 1

    print(f"\nRun {result.run_id}: {result.labelled}/{result.highlights} highlights labelled")
    print(f"Read: {result.usage_read.calls} calls, {result.usage_read.input_tokens:,} in / {result.usage_read.output_tokens:,} out tokens")
    print(f"Merge: {result.usage_merge.calls} calls, {result.usage_merge.input_tokens:,} in / {result.usage_merge.output_tokens:,} out tokens")
    print(f"\n{len(result.topics)} topics:")
    for t in result.topics:
        print(f"  {len(t['highlight_ids']):5d}  {t['name']}: {t['definition']}")
    print(f"\nLabels dropped as restating a guide question: {len(result.echo_labels)}")
    print(f"Conversations with no highlights (no topics): {len(result.uncovered_conversations)}")
    for w in result.warnings[:20]:
        print(f"  warning: {w}")
    print(f"\nImport file: {result.run_dir / 'topic_codebook.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
