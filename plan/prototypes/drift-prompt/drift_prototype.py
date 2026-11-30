"""Throwaway: compare the current drift prompt with the redesigned one on a few topic codes.

Run from Tagging/backend with TAGGING_DB_PATH pointing at a COPY of db/tagging.db.
  .venv/bin/python <this> --dry-run      prompts only, no calls
  .venv/bin/python <this>                8 paid calls (old + new prompt x 4 codes)
Writes nothing to any database; results go to results.json next to this file.
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import select

from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.models import Code
from app.models_cortico import Highlight
from app.services import drift, judgments, rules

CODE_IDS = [86, 88, 89, 90]
MODEL, EFFORT = "gpt-6.2-sol", "low"
OUT = Path(__file__).with_name("results.json")

CHANGE_TYPES = ["narrow", "widen", "reframe", "threshold_only", "no_change"]
ALLOWED = {
    "narrow": {"definition", "include", "exclude"},
    "widen": {"definition", "include", "exclude"},
    "reframe": {"name", "definition", "include", "exclude"},
    "threshold_only": {"threshold"},
    "no_change": set(),
}

NEW_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "change_type": {"type": "string", "enum": CHANGE_TYPES},
        "name": {"type": ["string", "null"]},
        "definition": {"type": ["string", "null"]},
        "threshold": {"type": ["number", "null"]},
        "include": {"type": "array", "items": {"type": "string"}},
        "exclude": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": ["string", "null"]},
    },
    "required": ["change_type", "name", "definition", "threshold", "include", "exclude", "reason"],
    "additionalProperties": False,
}


def build_new_prompt(db, code: Code, disagreeing: list[int], texts: dict[int, str]) -> str:
    include, exclude = rules.current_rules(db, code.id)
    others = list(
        db.scalars(
            select(Code)
            .where(Code.codebook_id == code.codebook_id, Code.status == "ACTIVE", Code.id != code.id)
            .order_by(Code.display_order, Code.id)
        )
    )
    labels = ((code.x_source or {}).get("topic_report") or {}).get("labels") or []
    examples = drift._judged_examples(db, code, disagreeing)

    def bullet(items: list[str]) -> str:
        return "\n".join(f"- {i}" for i in items) if items else "(none)"

    lines = [
        "You maintain one topic in a topic codebook for recorded community conversations. A topic names",
        "what people are talking about. An AI tagger applies the topic to highlights, and a researcher",
        "gives a verdict on each one. The researcher's verdict is the standard for right and wrong.",
        "",
        "Read the disagreements below, decide what they show, and make one change of one type:",
        "- narrow: the tagger says yes where the researcher says no, so fewer highlights should count.",
        "- widen: the tagger says no where the researcher says yes, so more highlights should count.",
        "- reframe: the topic is drawn around the wrong subject; rename it and redraw the definition.",
        "- threshold_only: the definition is right but the tagger's probabilities fall on the wrong side",
        "  of the cutoff; change only the threshold (the probability, 0 to 1, at or above which a call is yes).",
        "- no_change: the disagreements are borderline or not the topic's fault; change nothing and give a",
        "  one-sentence reason.",
        "",
        "Change the definition first. Write the full new definition in 40 to 60 words, ideally in the",
        "codebook's style (\"Use for ... This includes ...\"). Name subjects in general terms; never describe",
        "or quote a particular highlight. Rules are a last resort: at most 2 include and 2 exclude rules,",
        "each under 25 words and each covering a kind of highlight, not a case. A rule never names another",
        "topic. A highlight can belong to several topics, so don't narrow this topic only because another",
        "topic also fits.",
        "",
        "Fields: narrow and widen may set definition and rules; reframe may also set name; threshold_only",
        "sets only threshold; no_change sets none. Return null (or an empty list for rules) for every field",
        "you leave unchanged. reason is null unless change_type is no_change.",
        "",
        "## Topic",
        f"Name: {code.name}",
        f"Definition: {code.definition}",
        f"Threshold: {code.threshold}",
        "Include rules:",
        bullet(include),
        "Exclude rules:",
        bullet(exclude),
        "",
        "## Subjects this topic was built from",
        ", ".join(labels[:20]) if labels else "(none)",
        "",
        "## Other topics in the codebook",
        bullet([f"{o.name}: {o.definition}" for o in others]),
        "",
        f"## Judged highlights ({len(disagreeing)} disagreements listed first)",
    ]
    dset = set(disagreeing)
    for i, (hid, human, p) in enumerate(examples, 1):
        verdict = "applies" if human == "applied" else "does not apply"
        prob = "none" if p is None else f"{p:.2f}"
        tag = " [DISAGREEMENT]" if hid in dset else ""
        lines += [f"{i}.{tag} Researcher: {verdict}. Tagger probability: {prob}.", f"   Text: {texts.get(hid, '')}"]
    return "\n".join(lines)


class Client:
    def __init__(self) -> None:
        from openai import OpenAI

        key = get_config().openai_api_key()
        if not key:
            raise SystemExit("OPENAI_API_KEY is not set.")
        self._c = OpenAI(api_key=key, **drift.client_options())

    def propose(self, prompt: str, schema: dict) -> tuple[dict, int, int, float]:
        t = time.monotonic()
        r = self._c.responses.create(
            model=MODEL, reasoning={"effort": EFFORT}, input=prompt,
            text={"format": {"type": "json_schema", "name": "drift_proposal", "schema": schema, "strict": True}},
        )
        u = r.usage
        return json.loads(r.output_text), int(u.input_tokens), int(u.output_tokens), time.monotonic() - t


def main() -> None:
    dry = "--dry-run" in sys.argv
    jobs = []
    with TaggingSession() as db:
        for cid in CODE_IDS:
            code = db.get(Code, cid)
            dis = judgments.disagreements(db, cid)
            ex = drift._judged_examples(db, code, dis)
            with CorticoSession() as s:
                ids = [h for h, _, _ in ex]
                texts = dict(s.execute(select(Highlight.id, Highlight.text).where(Highlight.id.in_(ids))).all())
            old = drift.build_prompt(db, code, disagreeing=dis)
            new = build_new_prompt(db, code, dis, texts)
            meta = {"code_id": cid, "name": code.name, "definition": code.definition,
                    "disagreements": len(dis), "judged": len(ex)}
            jobs += [(meta, "old", old, drift.OUTPUT_SCHEMA), (meta, "new", new, NEW_SCHEMA)]
            print(f"{code.name}: {len(dis)} disagreements, {len(ex)} judged; prompt chars old {len(old)}, new {len(new)}")
    if dry:
        print("\n--- sample new prompt (first code) ---\n" + jobs[1][2][:4000])
        return

    client = Client()

    def run(job):
        meta, kind, prompt, schema = job
        try:
            out, tin, tout, secs = client.propose(prompt, schema)
            return {**meta, "prompt_kind": kind, "output": out, "input_tokens": tin, "output_tokens": tout,
                    "seconds": round(secs, 1)}
        except Exception as exc:  # noqa: BLE001
            return {**meta, "prompt_kind": kind, "error": f"{type(exc).__name__}: {exc}"}

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, jobs))
    OUT.write_text(json.dumps(results, indent=2))
    for r in results:
        print(r["name"], r["prompt_kind"], r.get("error") or f'{r["input_tokens"]}+{r["output_tokens"]} tok, {r["seconds"]}s')


if __name__ == "__main__":
    main()
