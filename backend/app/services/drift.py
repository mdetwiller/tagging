from __future__ import annotations

import hashlib
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_config
from ..db import CorticoSession, TaggingSession
from ..models import Code, CodeRevision, Coding, DriftProposal, ProposalScore
from ..models_cortico import Highlight
from ..schemas import CodeEdit
from ..tenant import start_thread, tenant_key
from . import bulk_state, judgments, marks, rules, search_run
from .codebook_edit import CodeNotFound, edit_code
from .export import _iso
from .jev import HttpJevClient, JevClient, JevError, build_keyed_request, parse_keyed_noul

log = logging.getLogger(__name__)

MAX_RULES = 8  # a researcher's own edit when accepting
PROPOSAL_MAX_RULES = 2  # what a drafted proposal may set per list
MAX_TOPIC_LABELS = 20
ESTIMATED_OUTPUT_TOKENS = 1000
CORRECTIONS_HEADING = "Corrections since the bulk run (weigh these most):"
EDGE_TAG = "[edge case: belongs, but borderline]"
STAR_TAG = "[starred by the researcher: a clear example]"

CHANGE_TYPES = ("narrow", "widen", "reframe", "threshold_only", "no_change")
REWRITE = "rewrite"  # only "Rewrite from examples" (draft_rewrite) drafts this type
# The fields each change type may set; anything else the model returns is dropped.
CHANGE_FIELDS: dict[str, frozenset[str]] = {
    "narrow": frozenset({"definition", "include", "exclude"}),
    "widen": frozenset({"definition", "include", "exclude"}),
    "reframe": frozenset({"name", "definition", "include", "exclude"}),
    "threshold_only": frozenset({"threshold"}),
    "no_change": frozenset(),
    REWRITE: frozenset({"name", "definition", "include", "exclude"}),
}

OUTPUT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "change_type": {"type": "string", "enum": list(CHANGE_TYPES)},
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

REWRITE_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "definition": {"type": "string"},
        "include": {"type": "array", "items": {"type": "string"}},
        "exclude": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["name", "definition", "include", "exclude"],
    "additionalProperties": False,
}


class CodeRetired(ValueError):
    pass


class TokenCapReached(RuntimeError):
    pass


class ProposalOpen(RuntimeError):
    pass


class TooFewExamples(RuntimeError):
    pass


class DriftCallError(RuntimeError):
    """A call that failed after the model had used tokens (for example, unparseable output)."""

    def __init__(self, message: str, input_tokens: int = 0, output_tokens: int = 0) -> None:
        super().__init__(message)
        self.input_tokens, self.output_tokens = input_tokens, output_tokens


class DraftFailed(RuntimeError):
    def __init__(self, proposal: DriftProposal, message: str) -> None:
        super().__init__(message)
        self.proposal = proposal


class DriftClient(Protocol):
    def propose(self, prompt: str, schema: dict) -> tuple[dict, int, int]:
        """The parsed JSON output, input tokens and output tokens."""
        ...


def client_options() -> dict:
    """OpenAI client settings other than the key."""
    config = get_config()
    return {"base_url": config.openai_base_url() or None, "timeout": config.drift.timeout_seconds}


class OpenAIDriftClient:
    """Paid. Never construct this in tests."""

    def __init__(self) -> None:
        config = get_config()
        api_key = config.openai_api_key()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set in the environment or backend/.env.")
        from openai import OpenAI

        self._client = OpenAI(api_key=api_key, **client_options())
        self._model = config.drift.model
        self._effort = config.drift.reasoning_effort

    def propose(self, prompt: str, schema: dict) -> tuple[dict, int, int]:
        response = self._client.responses.create(
            model=self._model,
            reasoning={"effort": self._effort},
            input=prompt,
            text={"format": {"type": "json_schema", "name": "drift_proposal", "schema": schema, "strict": True}},
        )
        usage = getattr(response, "usage", None)
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        try:
            output = json.loads(response.output_text)
        except (TypeError, ValueError) as exc:
            raise DriftCallError(f"Unparseable model output: {exc}", input_tokens, output_tokens) from exc
        return output, input_tokens, output_tokens


def estimate_tokens(prompt: str) -> int:
    return len(prompt) // 4 + ESTIMATED_OUTPUT_TOKENS


def _local_day_utc(now: datetime | None) -> tuple[datetime, datetime]:
    """[start, end) of now's local calendar day, as naive UTC to match stored created_at.
    A naive `now` is taken as local time."""
    local = (now or datetime.now()).astimezone()
    start = datetime.combine(local.date(), time()).astimezone()
    end = datetime.combine(local.date() + timedelta(days=1), time()).astimezone()
    return (
        start.astimezone(timezone.utc).replace(tzinfo=None),
        end.astimezone(timezone.utc).replace(tzinfo=None),
    )


def today_tokens(db: Session, now: datetime | None = None) -> int:
    """Tokens of every proposal (any status) created on now's local calendar day."""
    start, end = _local_day_utc(now)
    total = db.scalar(
        select(func.coalesce(func.sum(DriftProposal.tokens), 0)).where(
            DriftProposal.created_at >= start, DriftProposal.created_at < end
        )
    )
    return int(total or 0)


def _base(db: Session, code: Code) -> dict:
    include, exclude = rules.current_rules(db, code.id)
    return {
        "name": code.name, "definition": code.definition, "threshold": code.threshold,
        "include": include, "exclude": exclude,
    }


def _judged_examples(
    db: Session, code: Code, disagreeing: list[int]
) -> list[tuple[int, str, float | None, bool, bool]]:
    """(highlight_id, human verdict, AI probability, edge case, starred) for human-judged
    highlights: disagreements first in the given order, then starred highlights (newest star
    first), then the newest other judgments, at most max_judged_examples. An edge case is left
    out unless it disagrees."""
    facilitator = marks.facilitator_ids(db)
    edge = set(marks.edge_case_ids(db, code.id))
    starred = marks.starred_ids(db, code.id)
    latest = {
        hid: l
        for (_, hid), l in judgments.latest_by_pair(db, [code.id]).items()
        if l.human is not None and hid not in facilitator
    }
    disagreeing_set = set(disagreeing)
    star_first = [h for h in reversed(starred) if h in latest and h not in disagreeing_set]
    star_set = set(starred)
    others = sorted(
        (h for h in latest if h not in disagreeing_set and h not in edge and h not in star_set),
        key=lambda h: -latest[h].human_id,
    )
    ordered = [h for h in disagreeing if h in latest] + star_first + others
    limit = get_config().drift.max_judged_examples
    return [
        (h, latest[h].human, latest[h].ai_probability, h in edge, h in star_set) for h in ordered[:limit]
    ]


def _corrections_first(db: Session, code_id: int, disagreeing: list[int]) -> tuple[list[int], set[int]]:
    """The disagreements with the bulk run's corrections first (dismissing the flag doesn't
    demote them), and the corrections among them."""
    corrected = set(bulk_state.corrections(db, code_id, ignore_dismissed=True)) & set(disagreeing)
    return [h for h in disagreeing if h in corrected] + [h for h in disagreeing if h not in corrected], corrected


def build_prompt(
    db: Session, code: Code, db_c: Session | None = None, disagreeing: list[int] | None = None
) -> str:
    """`disagreeing` is the code's disagreements() when the caller already has them. Written for
    topic codebooks, where one highlight may belong to several topics."""
    include, exclude = rules.current_rules(db, code.id)
    others = list(
        db.scalars(
            select(Code)
            .where(Code.codebook_id == code.codebook_id, Code.status == "ACTIVE", Code.id != code.id)
            .order_by(Code.display_order, Code.id)
        )
    )
    if disagreeing is None:
        disagreeing = judgments.disagreements(db, code.id)
    ordered, corrected = _corrections_first(db, code.id, disagreeing)
    examples = _judged_examples(db, code, ordered)
    labels = _topic_labels(code)
    threshold_allowed = len(disagreeing) >= get_config().drift.min_disagreements_for_threshold

    def load_texts(s: Session) -> dict[int, str]:
        ids = [h for h, *_ in examples]
        return dict(s.execute(select(Highlight.id, Highlight.text).where(Highlight.id.in_(ids))).all()) if ids else {}

    if db_c is not None:
        texts = load_texts(db_c)
    else:
        with CorticoSession() as s:
            texts = load_texts(s)

    def bullet(items: list[str]) -> str:
        return "\n".join(f"- {i}" for i in items) if items else "(none)"

    types = [
        "- narrow: the tagger says yes where the researcher says no, so fewer highlights should count.",
        "- widen: the tagger says no where the researcher says yes, so more highlights should count.",
        "- reframe: the topic is drawn around the wrong subject; rename it and redraw the definition.",
    ]
    if threshold_allowed:
        types += [
            "- threshold_only: the definition is right but the tagger's probabilities fall on the wrong side",
            "  of the cutoff; change only the threshold (the probability, 0 to 1, at or above which a call is yes).",
        ]
    types += [
        "- no_change: the disagreements are borderline or not the topic's fault; change nothing and give a",
        "  one-sentence reason.",
    ]
    fields = "narrow and widen may set definition and rules; reframe may also set name; "
    fields += "threshold_only sets only threshold; " if threshold_allowed else ""
    fields += "no_change sets none."

    lines = [
        "You maintain one topic in a topic codebook for recorded community conversations. A topic names",
        "what people are talking about. An AI tagger applies the topic to highlights, and a researcher",
        "gives a verdict on each one. The researcher's verdict is the standard for right and wrong.",
        "",
        "Read the disagreements below, decide what they show, and make one change of one type:",
        *types,
        "",
        "Change the definition first. Write the full new definition in 40 to 60 words, ideally in the",
        "codebook's style (\"Use for ... This includes ...\"). Name subjects in general terms; never describe",
        f"or quote a particular highlight. Rules are a last resort: at most {PROPOSAL_MAX_RULES} include and "
        f"{PROPOSAL_MAX_RULES} exclude rules,",
        "each under 25 words and each covering a kind of highlight, not a case. A rule never names another",
        "topic. A highlight can belong to several topics, so don't narrow this topic only because another",
        "topic also fits.",
        "",
        f"Fields: {fields} Return null for every field you leave unchanged; an empty list leaves that",
        "list's rules unchanged, and a rules list you return replaces the current one. reason is null",
        "unless change_type is no_change.",
        "",
        "Corrections are verdicts the researcher gave after the tagger had tagged every highlight; weigh",
        f"them most. {EDGE_TAG} marks a highlight the researcher says belongs to the topic only just;",
        "an include rule covering its kind may fit.",
        f"{STAR_TAG} marks a highlight the researcher picked as a clear example of the topic; a new",
        "definition should still cover it.",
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
        ", ".join(labels) if labels else "(none)",
        "",
        "## Other topics in the codebook",
        bullet([f"{o.name}: {o.definition}" for o in others]),
        "",
        f"## Judged highlights ({len(disagreeing)} disagreements listed first)",
    ]
    disagreeing_set = set(disagreeing)
    for i, (hid, human, p, edge, star) in enumerate(examples, 1):
        if corrected and i == 1:
            lines.append(CORRECTIONS_HEADING)
        elif corrected and examples[i - 2][0] in corrected and hid not in corrected:
            lines.append("Other judged highlights:")
        verdict = "applies" if human == "applied" else "does not apply"
        prob = "none" if p is None else f"{p:.2f}"
        tag = " [DISAGREEMENT]" if hid in disagreeing_set else ""
        flag = (f" {EDGE_TAG}" if edge else "") + (f" {STAR_TAG}" if star else "")
        lines += [
            f"{i}.{tag} Researcher: {verdict}. Tagger probability: {prob}.{flag}",
            f"   Text: {texts.get(hid, '')}",
        ]
    return "\n".join(lines)


def _topic_labels(code: Code) -> list[str]:
    """The read-pass labels a pipeline topic was merged from (none for other codes)."""
    report = (code.x_source or {}).get("topic_report") if isinstance(code.x_source, dict) else None
    labels = report.get("labels") if isinstance(report, dict) else None
    if not isinstance(labels, list):
        return []
    return [str(label) for label in labels if isinstance(label, str) and label.strip()][:MAX_TOPIC_LABELS]


def _clean_rules(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [s.strip() for s in value if isinstance(s, str) and s.strip()][:PROPOSAL_MAX_RULES]


def _validate(db: Session, code: Code, base: dict, output: dict, n_disagreements: int) -> tuple[str | None, dict]:
    """The change type (None when the model gave none it may use) and only the fields that the
    type allows, pass validation and differ from `base`. A threshold change needs at least
    drift.min_disagreements_for_threshold disagreements."""
    change_type = output.get("change_type")
    if change_type not in CHANGE_FIELDS:
        return None, {}
    allowed = set(CHANGE_FIELDS[change_type])
    if n_disagreements < get_config().drift.min_disagreements_for_threshold:
        allowed.discard("threshold")
    output = {k: v for k, v in output.items() if k in allowed}
    proposed: dict = {}

    name = output.get("name")
    if isinstance(name, str) and name.strip() and name.strip() != base["name"]:
        taken = {
            n.strip().casefold()
            for n in db.scalars(
                select(Code.name).where(
                    Code.codebook_id == code.codebook_id, Code.status == "ACTIVE", Code.id != code.id
                )
            )
        }
        if name.strip().casefold() not in taken:
            proposed["name"] = name.strip()

    definition = output.get("definition")
    if isinstance(definition, str) and definition.strip() and definition.strip() != base["definition"]:
        proposed["definition"] = definition.strip()

    threshold = output.get("threshold")
    if (
        isinstance(threshold, (int, float))
        and not isinstance(threshold, bool)
        and 0 <= threshold <= 1
        and float(threshold) != base["threshold"]
    ):
        proposed["threshold"] = float(threshold)

    for field in ("include", "exclude"):
        cleaned = _clean_rules(output.get(field))
        # A rewrite replaces the rules outright, so an empty list clears them.
        if cleaned is not None and (cleaned or change_type == REWRITE) and cleaned != base[field]:
            proposed[field] = cleaned
    return change_type, proposed


def _suggested(db: Session, code_id: int) -> DriftProposal | None:
    return db.scalars(
        select(DriftProposal)
        .where(DriftProposal.code_id == code_id, DriftProposal.status == "suggested")
        .order_by(DriftProposal.id.desc())
        .limit(1)
    ).first()


def _waiting_no_change(db: Session, code_id: int, judged_count: int) -> DriftProposal | None:
    """The code's newest drafted answer when it is a no-change answer and fewer than
    drift.redraft_after_judgments verdicts have been added since; otherwise None."""
    newest = db.scalars(
        select(DriftProposal)
        .where(DriftProposal.code_id == code_id, DriftProposal.status != "failed")
        .order_by(DriftProposal.id.desc())
        .limit(1)
    ).first()
    if newest is None or newest.status != "no_change" or (newest.ai_metadata or {}).get("mode") == REWRITE:
        return None
    saved = (newest.ai_metadata or {}).get("judged_count")
    if not isinstance(saved, int) or judged_count >= saved + get_config().drift.redraft_after_judgments:
        return None
    return newest


def draft(
    db: Session, code_id: int, session_judgments: int, client: DriftClient, now: datetime | None = None
) -> DriftProposal | None:
    """Drafts a proposal for the code, or returns its open `suggested` one without a call.
    None means the code has no disagreement, so nothing was called or saved."""
    code = db.get(Code, code_id)
    if code is None:
        raise CodeNotFound(code_id)
    if code.status == "RETIRED":
        raise CodeRetired(f"Code {code_id} is retired.")

    existing = _suggested(db, code_id)
    if existing is not None:
        return existing

    disagreeing = judgments.disagreements(db, code_id)
    if not disagreeing:
        return None

    config = get_config().drift
    judged_count = len(_judged(db, code_id))
    answered = _waiting_no_change(db, code_id, judged_count)
    if answered is not None:
        return answered
    prompt = build_prompt(db, code, disagreeing=disagreeing)
    if today_tokens(db, now) + estimate_tokens(prompt) > config.daily_token_cap:
        raise TokenCapReached("Daily drift token limit reached")

    metadata = {
        "model": config.model, "reasoning_effort": config.reasoning_effort, "prompt": prompt,
        "judged_count": judged_count,
    }
    return _call_and_save(db, code, prompt, OUTPUT_SCHEMA, metadata, disagreeing, session_judgments, client, now)


def _call_and_save(
    db: Session,
    code: Code,
    prompt: str,
    schema: dict,
    metadata: dict,
    disagreeing: list[int],
    session_judgments: int,
    client: DriftClient,
    now: datetime | None,
    rewrite: bool = False,
) -> DriftProposal:
    """Calls the model, validates its answer and saves the proposal (failed on a client error)."""
    created_at = (now or datetime.now()).astimezone(timezone.utc)
    base = _base(db, code)
    proposal = DriftProposal(
        code_id=code.id, base=base, disagreements=disagreeing, session_judgments=session_judgments,
        created_at=created_at,
    )
    try:
        output, input_tokens, output_tokens = client.propose(prompt, schema)
    except Exception as exc:  # noqa: BLE001  any client failure is recorded, then reported as 502
        proposal.status = "failed"
        proposal.proposed = {}
        used_in = int(getattr(exc, "input_tokens", 0) or 0)
        used_out = int(getattr(exc, "output_tokens", 0) or 0)
        proposal.tokens = used_in + used_out
        proposal.ai_metadata = {
            **metadata, "input_tokens": used_in, "output_tokens": used_out, "error": f"{type(exc).__name__}: {exc}",
        }
        db.add(proposal)
        db.commit()
        db.refresh(proposal)
        raise DraftFailed(proposal, str(exc)) from exc

    output = output if isinstance(output, dict) else {}
    if rewrite:
        output = {**output, "change_type": REWRITE}
    elif output.get("change_type") == REWRITE:
        output = {**output, "change_type": None}
    change_type, proposed = _validate(db, code, base, output, len(disagreeing))
    reason = output.get("reason")
    proposal.status = "suggested" if proposed else "no_change"
    proposal.proposed = proposed
    # Only a no-change answer keeps its reason; a suggested change carries no rationale.
    proposal.rationale = reason.strip() if not proposed and isinstance(reason, str) else ""
    proposal.tokens = int(input_tokens) + int(output_tokens)
    proposal.ai_metadata = {
        **metadata, "input_tokens": int(input_tokens), "output_tokens": int(output_tokens),
        "change_type": change_type if proposed else "no_change",
    }
    db.add(proposal)
    db.commit()
    db.refresh(proposal)
    return proposal


def _rewrite_examples(db: Session, code: Code) -> list[tuple[int, bool, bool, bool]]:
    """(highlight_id, applies, edge case, starred) for every judged highlight of the code, leaving
    out facilitator turns: the yeses first (starred, newest star first, then newest verdict
    first), then the nos (newest first), at most drift.rewrite_max_examples, split so the nos
    keep at least a third of the slots when there are that many."""
    judged = _judged(db, code.id)
    latest = judgments.latest_by_pair(db, [code.id])
    newest = lambda h: -latest[(code.id, h)].human_id  # noqa: E731
    edge = set(marks.edge_case_ids(db, code.id))
    starred = marks.starred_ids(db, code.id)
    star_set = set(starred)
    yes = [h for h in reversed(starred) if judged.get(h) == "applied"]
    yes += sorted((h for h, v in judged.items() if v == "applied" and h not in star_set), key=newest)
    no = sorted((h for h, v in judged.items() if v == "not_applied"), key=newest)
    limit = get_config().drift.rewrite_max_examples
    n_no = min(len(no), max(limit // 3, limit - len(yes)))
    n_yes = min(len(yes), limit - n_no)
    return [(h, True, h in edge, h in star_set) for h in yes[:n_yes]] + [
        (h, False, False, False) for h in no[:n_no]
    ]


def build_rewrite_prompt(db: Session, code: Code, db_c: Session | None = None) -> str:
    """Asks for a topic written fresh from the researcher's verdicts. The code's current name,
    definition, rules and topic labels are left out on purpose, so the draft isn't anchored on them."""
    examples = _rewrite_examples(db, code)
    others = list(
        db.scalars(
            select(Code)
            .where(Code.codebook_id == code.codebook_id, Code.status == "ACTIVE", Code.id != code.id)
            .order_by(Code.display_order, Code.id)
        )
    )

    def load_texts(s: Session) -> dict[int, str]:
        ids = [h for h, *_ in examples]
        return dict(s.execute(select(Highlight.id, Highlight.text).where(Highlight.id.in_(ids))).all()) if ids else {}

    if db_c is not None:
        texts = load_texts(db_c)
    else:
        with CorticoSession() as s:
            texts = load_texts(s)

    lines = [
        "You write one topic for a topic codebook of recorded community conversations. A topic names",
        "what people are talking about. A researcher has judged the highlights below: each one either",
        "belongs to the topic or does not. Write the topic from these verdicts alone.",
        "",
        "Give it a short name (2 to 6 words) and a definition of 40 to 60 words, ideally in the codebook's",
        "style (\"Use for ... This includes ...\"). The definition must cover the highlights that belong and",
        "leave out the ones that don't. Name subjects in general terms; never describe or quote a particular",
        f"highlight. Rules are a last resort: at most {PROPOSAL_MAX_RULES} include and {PROPOSAL_MAX_RULES} "
        "exclude rules, each under 25",
        "words and each covering a kind of highlight, not a case; return empty lists when the definition is",
        "enough. A rule never names another topic. A highlight can belong to several topics, so a highlight",
        "that also fits another topic below may still belong to this one; the name must differ from theirs.",
        "",
        f"{STAR_TAG} marks a highlight the researcher picked as a clear example; the definition must cover it.",
        f"{EDGE_TAG} marks a highlight that belongs only just.",
        "",
        "## Other topics in the codebook",
        "\n".join(f"- {o.name}: {o.definition}" for o in others) if others else "(none)",
        "",
        "## Highlights that belong",
    ]
    belong = [e for e in examples if e[1]]
    rest = [e for e in examples if not e[1]]
    for i, (hid, _, edge, star) in enumerate(belong, 1):
        flag = (f" {EDGE_TAG}" if edge else "") + (f" {STAR_TAG}" if star else "")
        lines.append(f"{i}.{flag} {texts.get(hid, '')}")
    lines += ["", "## Highlights that do not belong"]
    lines += [f"{i}. {texts.get(hid, '')}" for i, (hid, *_) in enumerate(rest, 1)] or ["(none)"]
    return "\n".join(lines)


def draft_rewrite(
    db: Session, code_id: int, session_judgments: int, client: DriftClient, now: datetime | None = None
) -> DriftProposal:
    """"Rewrite from examples": a proposal whose name, definition and rules are written fresh from
    the code's judged highlights, without the current ones. Refused while a proposal is open or
    with fewer than drift.rewrite_min_yes judged yeses. Needs no disagreement."""
    code = db.get(Code, code_id)
    if code is None:
        raise CodeNotFound(code_id)
    if code.status == "RETIRED":
        raise CodeRetired(f"Code {code_id} is retired.")
    if _suggested(db, code_id) is not None:
        raise ProposalOpen("Accept or reject the open proposal before rewriting.")
    config = get_config().drift
    judged = _judged(db, code_id)
    yeses = sum(1 for v in judged.values() if v == "applied")
    if yeses < config.rewrite_min_yes:
        raise TooFewExamples(
            f"Judge at least {config.rewrite_min_yes} highlights that fit before rewriting ({yeses} so far)."
        )
    prompt = build_rewrite_prompt(db, code)
    if today_tokens(db, now) + estimate_tokens(prompt) > config.daily_token_cap:
        raise TokenCapReached("Daily drift token limit reached")
    metadata = {
        "model": config.model, "reasoning_effort": config.reasoning_effort, "prompt": prompt,
        "judged_count": len(judged), "mode": REWRITE,
        "example_count": len(_rewrite_examples(db, code)),
    }
    return _call_and_save(
        db, code, prompt, REWRITE_SCHEMA, metadata, judgments.disagreements(db, code_id), session_judgments,
        client, now, rewrite=True,
    )


def stale_parts(db: Session, p: DriftProposal) -> list[str]:
    """For a suggested proposal, the parts whose live value no longer matches `base` (accepting
    them would be refused). Empty for any other status."""
    if p.status != "suggested" or not p.base:
        return []
    code = db.get(Code, p.code_id)
    if code is None:
        return []
    current = _base(db, code)
    return [
        part for part, fields in PART_FIELDS.items() if any(current[f] != p.base.get(f) for f in fields)
    ]


def serialize_proposal(db: Session, p: DriftProposal) -> dict:
    return {
        "id": p.id,
        "code_id": p.code_id,
        "status": p.status,
        "base": p.base,
        "proposed": p.proposed,
        "applied": p.applied,
        "rationale": p.rationale,
        "change_type": (p.ai_metadata or {}).get("change_type"),
        "disagreements": p.disagreements,
        "session_judgments": p.session_judgments,
        "ai_metadata": p.ai_metadata,
        "tokens": p.tokens,
        "score_status": p.score_status,
        "score_summary": p.score_summary,
        "created_at": _iso(p.created_at),
        "decided_at": _iso(p.decided_at),
        "stale_parts": stale_parts(db, p),
    }


def proposals_for(db: Session, code_id: int) -> list[DriftProposal]:
    """Newest first."""
    if db.get(Code, code_id) is None:
        raise CodeNotFound(code_id)
    return list(
        db.scalars(select(DriftProposal).where(DriftProposal.code_id == code_id).order_by(DriftProposal.id.desc()))
    )


# "Test with Jev": re-score a proposal against the code's human-judged highlights.

CUR, NEW = "cur", "new"
_score_threads: dict[tuple[str, int], threading.Thread] = {}


class ProposalNotFound(LookupError):
    pass


class ScoreConflict(RuntimeError):
    pass


def get_proposal(db: Session, proposal_id: int) -> DriftProposal:
    proposal = db.get(DriftProposal, proposal_id)
    if proposal is None:
        raise ProposalNotFound(f"Proposal {proposal_id} does not exist.")
    return proposal


def _judged(db: Session, code_id: int) -> dict[int, str]:
    """highlight_id -> latest human verdict, for highlights whose latest human row for the code
    is applied or not_applied, leaving out facilitator turns."""
    facilitator = marks.facilitator_ids(db)
    return {
        hid: latest.human
        for (_, hid), latest in judgments.latest_by_pair(db, [code_id]).items()
        if latest.human in ("applied", "not_applied") and hid not in facilitator
    }


class _Scoring:
    """Running totals of one score run; the summary is built only from this run's answers."""

    def __init__(self, current_threshold: float, proposed_threshold: float) -> None:
        self.current_threshold, self.proposed_threshold = current_threshold, proposed_threshold
        self.before: list[tuple[bool, bool]] = []
        self.after: list[tuple[bool, bool]] = []
        self.missing_answers = 0
        self.failed_requests = 0

    def add(self, human: str, current_p: float | None, proposed_p: float | None) -> None:
        yes = human == "applied"
        if current_p is not None:
            self.before.append((yes, current_p >= self.current_threshold))
        if proposed_p is not None:
            self.after.append((yes, proposed_p >= self.proposed_threshold))

    def summary(self) -> dict:
        return {
            "before": judgments.agreement_stats(self.before),
            "after": judgments.agreement_stats(self.after),
            "missing_answers": self.missing_answers,
            "failed_requests": self.failed_requests,
        }


def score_proposal(db_c: Session, db_t: Session, proposal_id: int, client: JevClient) -> None:
    """For each highlight judged by a human for the proposal's code, the current side is Jev's
    saved call on the current version (`judgments.current_calls_many`, the one agreement on
    the current version reads), and the proposed side asks Jev the proposed question (`new`),
    with the highlight left out of its examples. Jev is asked the current question (`cur`) only
    for a highlight with no saved call. When the two texts are the same (a threshold-only
    proposal) the current probability is scored against both thresholds and Jev is asked only
    where it has no saved call. Appends proposal_score rows and replaces score_summary; writes
    nothing to `coding`. Failure rules match search_run._Judging. On any error the score is marked
    failed, rows already committed stay, and the error is re-raised."""
    scoring: _Scoring | None = None
    try:
        proposal = get_proposal(db_t, proposal_id)
        code = db_t.get(Code, proposal.code_id)
        proposed = dict(proposal.proposed or {})
        scoring = _Scoring(code.threshold, float(proposed.get("threshold", code.threshold)))
        proposal.score_status, proposal.score_summary = "running", scoring.summary()
        db_t.commit()

        judged = _judged(db_t, code.id)
        texts = dict(
            db_c.execute(select(Highlight.id, Highlight.text).where(Highlight.id.in_(list(judged)))).all()
        ) if judged else {}
        hids = sorted(h for h in judged if h in texts)
        saved = {
            hid: p for (_, hid), p in judgments.current_calls_many(db_t, [code], {(code.id, h) for h in hids}).items()
        }
        config = get_config()
        size = max(1, config.search.jev_concurrency)
        failed_batches = 0

        def body(hid: int) -> tuple[dict | None, list[str]]:
            """The request and its question keys, or (None, []) when nothing needs asking. `cur`
            is asked only without a saved call; when the proposal changes only the threshold
            the two questions are the same text, so `cur` serves both and `new` is never asked."""
            cur = search_run.code_instructions(db_t, code, texts, exclude_highlight=hid)
            new = search_run.code_instructions(db_t, code, texts, exclude_highlight=hid, override=proposed)
            questions = [] if hid in saved else [(CUR, cur)]
            if cur != new:
                questions.append((NEW, new))
            if not questions:
                return None, []
            keys = [k for k, _ in questions]
            return build_keyed_request({"id": hid, "text": texts[hid]}, questions, config.jev.model), keys

        def record(hid: int, current_p: float | None, proposed_p: float | None) -> None:
            db_t.add(
                ProposalScore(
                    proposal_id=proposal_id, highlight_id=hid, human=judged[hid],
                    current_p=current_p, proposed_p=proposed_p,
                )
            )
            scoring.add(judged[hid], current_p, proposed_p)
            proposal.score_summary = scoring.summary()
            db_t.commit()

        with ThreadPoolExecutor(max_workers=size) as pool:
            for start in range(0, len(hids), size):
                batch = hids[start : start + size]
                requests = [body(hid) for hid in batch]
                futures = [pool.submit(client.judge, request) if request is not None else None for request, _ in requests]
                error: JevError | None = None
                batch_failures = 0
                for hid, (_, keys), future in zip(batch, requests, futures):
                    if future is None:
                        record(hid, saved[hid], saved[hid])
                        continue
                    try:
                        response = future.result()
                    except JevError as exc:
                        if exc.status in search_run.FATAL_JEV_STATUSES:
                            raise
                        log.warning("Proposal %s score: Jev request for highlight %s failed: %s", proposal_id, hid, exc)
                        error, batch_failures = exc, batch_failures + 1
                        scoring.failed_requests += 1
                        continue
                    answers, missing = parse_keyed_noul(response, keys)
                    scoring.missing_answers += len(missing)
                    current_p = saved[hid] if hid in saved else answers.get(CUR)
                    proposed_p = answers.get(NEW) if NEW in keys else current_p
                    record(hid, current_p, proposed_p)
                if batch_failures:
                    proposal.score_summary = scoring.summary()
                    db_t.commit()
                asked = sum(1 for f in futures if f is not None)
                failed_batches = failed_batches + 1 if asked and batch_failures == asked else 0
                if failed_batches >= search_run.MAX_CONSECUTIVE_FAILED_BATCHES:
                    raise error

        proposal.score_status, proposal.score_summary = "done", scoring.summary()
        db_t.commit()
    except Exception as exc:
        db_t.rollback()
        proposal = db_t.get(DriftProposal, proposal_id)
        if proposal is not None:
            proposal.score_status = "failed"
            proposal.score_summary = {
                **(scoring.summary() if scoring else {}), "error": f"{type(exc).__name__}: {exc}",
            }
            db_t.commit()
        raise


def outliers(db_c: Session, db_t: Session, proposal_id: int) -> dict:
    """The proposal's last Jev test per judged highlight, sorted into still wrong (disagreed
    before and after), newly wrong (agreed before, disagrees after), and counts of fixed and
    agreeing highlights. "Before" uses the threshold in `base`, "after" the proposed one. Each
    listed highlight carries `other_codes`, as a review row does (`judgments.other_codes_builder`)."""
    proposal = get_proposal(db_t, proposal_id)
    before_t = float(proposal.base.get("threshold", 0.5))
    after_t = float((proposal.proposed or {}).get("threshold", before_t))
    rows = db_t.scalars(
        select(ProposalScore).where(ProposalScore.proposal_id == proposal_id).order_by(ProposalScore.id)
    )
    latest = {row.highlight_id: row for row in rows}
    texts = dict(
        db_c.execute(select(Highlight.id, Highlight.text).where(Highlight.id.in_(list(latest)))).all()
    ) if latest else {}
    other_codes = judgments.other_codes_builder(db_t, proposal.code_id, list(latest))
    result: dict = {"still_wrong": [], "newly_wrong": [], "fixed": 0, "agreeing": 0, "unscored": 0}
    for hid in sorted(latest):
        row = latest[hid]
        if row.current_p is None or row.proposed_p is None:
            result["unscored"] += 1
            continue
        yes = row.human == "applied"
        agreed_before = (row.current_p >= before_t) == yes
        agrees_after = (row.proposed_p >= after_t) == yes
        if agrees_after:
            result["agreeing" if agreed_before else "fixed"] += 1
            continue
        result["still_wrong" if not agreed_before else "newly_wrong"].append(
            {
                "highlight_id": hid, "text": texts.get(hid, ""), "human": row.human,
                "current_p": row.current_p, "proposed_p": row.proposed_p, "other_codes": other_codes(hid),
            }
        )
    return result


def disagreement_rows(db_c: Session, db_t: Session, proposal_id: int) -> dict:
    """The proposal's disagreements as review rows, in the proposal's stored order, with each
    highlight's current verdict and edge-case mark; facilitator turns are left out."""
    proposal = get_proposal(db_t, proposal_id)
    code = db_t.get(Code, proposal.code_id)
    facilitator_at = marks.facilitator_marked_at(db_t)
    ids = [h for h in dict.fromkeys(proposal.disagreements or []) if h not in facilitator_at]
    this_code = judgments.latest_by_pair(db_t, [code.id], ids) if ids else {}
    row = judgments.row_builder(db_t, db_c, code, this_code, ids, {}, facilitator_at)
    return {"rows": [row(h) for h in ids]}


def start_score(proposal_id: int) -> None:
    """Marks a suggested proposal's score running and runs it on a daemon thread with its own
    sessions. Raises ProposalNotFound, or ScoreConflict when the proposal is not suggested, its
    code is not active, or any Jev job (search run or score) is running."""
    with search_run._lock():
        with TaggingSession() as db_t:
            proposal = get_proposal(db_t, proposal_id)
            if proposal.status != "suggested":
                raise ScoreConflict(f"Proposal {proposal_id} is {proposal.status}; only a suggested proposal can be scored.")
            code = db_t.get(Code, proposal.code_id)
            if code is None or code.status != "ACTIVE":
                status = code.status.lower() if code is not None else "missing"
                raise ScoreConflict(f"Code {proposal.code_id} is {status}; a proposal for it cannot be scored.")
            try:
                search_run.check_no_jev_job(db_t)
            except search_run.RunConflict as exc:
                raise ScoreConflict(str(exc)) from exc
            proposal.score_status, proposal.score_summary = "running", None
            db_t.commit()
        _score_threads[(tenant_key(), proposal_id)] = start_thread(
            _score_background, args=(proposal_id,), name=f"proposal-score-{proposal_id}"
        )


def _score_background(proposal_id: int) -> None:
    error = "The score stopped without finishing."
    try:
        with CorticoSession() as db_c, TaggingSession() as db_t:
            client = HttpJevClient()
            score_proposal(db_c, db_t, proposal_id, client)
    except Exception as exc:
        log.exception("Score of proposal %s failed", proposal_id)
        error = f"{type(exc).__name__}: {exc}"
    finally:
        # A score left running would refuse every Jev job until a restart.
        _fail_if_running(proposal_id, error)


def _fail_if_running(proposal_id: int, error: str) -> None:
    try:
        with TaggingSession() as db_t:
            proposal = db_t.get(DriftProposal, proposal_id)
            if proposal is not None and proposal.score_status == "running":
                proposal.score_status = "failed"
                proposal.score_summary = {**(proposal.score_summary or {}), "error": error}
                db_t.commit()
    except Exception:
        log.exception("Could not mark the score of proposal %s failed", proposal_id)


def join_score(proposal_id: int, timeout: float | None = None) -> None:
    thread = _score_threads.get((tenant_key(), proposal_id))
    if thread is not None:
        thread.join(timeout)


def fail_orphaned_scores(db_t: Session) -> None:
    """Scores left `running` by a stopped server have no thread; mark them failed."""
    for proposal in db_t.scalars(select(DriftProposal).where(DriftProposal.score_status == "running")):
        thread = _score_threads.get((tenant_key(), proposal.id))
        if thread is not None and thread.is_alive():
            continue
        proposal.score_status = "failed"
        proposal.score_summary = {**(proposal.score_summary or {}), "error": "The server stopped during the score."}
    db_t.commit()


# Deciding on a proposal: accept (optionally edited), dismiss, roll back.

CODE_FIELDS = ("name", "definition", "threshold")
RULE_FIELDS = ("include", "exclude")
PART_FIELDS: dict[str, tuple[str, ...]] = {
    "name": ("name",), "definition": ("definition",), "threshold": ("threshold",), "rules": RULE_FIELDS,
}


class DecisionConflict(RuntimeError):
    """The proposal or its code is not in a state that allows the decision (409)."""


class DecisionInvalid(ValueError):
    """The request itself is unusable (400)."""


def _taken_names(db: Session, code: Code) -> set[str]:
    return {
        n.strip().casefold()
        for n in db.scalars(
            select(Code.name).where(Code.codebook_id == code.codebook_id, Code.status == "ACTIVE", Code.id != code.id)
        )
    }


def _check_values(db: Session, code: Code, final: dict) -> dict:
    """`final` with strings trimmed, or DecisionInvalid."""
    checked = dict(final)
    if "name" in final:
        name = final["name"].strip() if isinstance(final["name"], str) else ""
        if not name:
            raise DecisionInvalid("A code name cannot be blank.")
        if name.casefold() in _taken_names(db, code):
            raise DecisionInvalid(f"Another active code is already named {name!r}.")
        checked["name"] = name
    if "definition" in final:
        definition = final["definition"].strip() if isinstance(final["definition"], str) else ""
        if not definition:
            raise DecisionInvalid("A definition cannot be blank.")
        checked["definition"] = definition
    if "threshold" in final:
        threshold = final["threshold"]
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
            raise DecisionInvalid("The threshold must be between 0 and 1.")
        checked["threshold"] = float(threshold)
    for field in RULE_FIELDS:
        if field not in final:
            continue
        items = final[field]
        if not isinstance(items, list) or not all(isinstance(s, str) and s.strip() for s in items):
            raise DecisionInvalid(f"Each {field} rule must be non-empty text.")
        if len(items) > MAX_RULES:
            raise DecisionInvalid(f"At most {MAX_RULES} {field} rules.")
        checked[field] = [s.strip() for s in items]
    return checked


def _apply(db: Session, code_id: int, values: dict, rules_source: str, proposal_id: int) -> list[int]:
    """Writes the code fields through edit_code (one code_revision per changed field) and, when
    `values` has rules, a new code_rules row. Returns the new code_revision ids."""
    before = db.scalar(select(func.max(CodeRevision.id)).where(CodeRevision.code_id == code_id)) or 0
    changes = {f: values[f] for f in CODE_FIELDS if f in values}
    if changes:
        edit_code(db, code_id, CodeEdit(**changes))
    if "include" in values and (values["include"], values["exclude"]) != rules.current_rules(db, code_id):
        rules.set_rules(db, code_id, values["include"], values["exclude"], source=rules_source, proposal_id=proposal_id)
    return list(
        db.scalars(
            select(CodeRevision.id)
            .where(CodeRevision.code_id == code_id, CodeRevision.id > before)
            .order_by(CodeRevision.id)
        )
    )


def _proposed_parts(proposed: dict) -> set[str]:
    return {part for part, fields in PART_FIELDS.items() if any(f in proposed for f in fields)}


def _write_test_calls(db: Session, proposal: DriftProposal, code: Code, column: str, only_if_latest: bool = False) -> int:
    """Writes the proposal's last Jev test answers (`column` is "proposed_p" or "current_p") as
    AI coding rows for the code, so agreement and the review read them as the latest calls. With
    only_if_latest, a highlight is skipped unless its latest AI row was written by this
    proposal (a newer run's call wins). Returns the number of rows written."""
    latest_scores: dict[int, ProposalScore] = {
        row.highlight_id: row
        for row in db.scalars(
            select(ProposalScore).where(ProposalScore.proposal_id == proposal.id).order_by(ProposalScore.id)
        )
    }
    answers = {h: getattr(row, column) for h, row in latest_scores.items() if getattr(row, column) is not None}
    if only_if_latest and answers:
        latest = judgments.latest_by_pair(db, [code.id], list(answers))
        ai_ids = {latest[(code.id, h)].ai_id: h for h in answers if (code.id, h) in latest}
        ours = {
            ai_ids[row_id]
            for row_id, meta in db.execute(select(Coding.id, Coding.ai_metadata).where(Coding.id.in_(list(ai_ids))))
            if (meta or {}).get("proposal_id") == proposal.id
        }
        answers = {h: p for h, p in answers.items() if h in ours}
    if not answers:
        return 0
    conversations = dict(
        db.execute(
            select(Coding.highlight_id, Coding.conversation_id).where(
                Coding.code_id == code.id, Coding.highlight_id.in_(list(answers))
            )
        ).all()
    )
    judged = list(_judged(db, code.id))
    needed = set(judged) | set(marks.starred_ids(db, code.id))
    with CorticoSession() as db_c:
        texts = dict(db_c.execute(select(Highlight.id, Highlight.text).where(Highlight.id.in_(list(needed)))).all())
    instructions = search_run.code_instructions(db, code, texts)
    metadata = {
        "model": get_config().jev.model,
        "run_id": None,
        "question_instructions_hash": hashlib.sha256(instructions.encode()).hexdigest(),
        "proposal_id": proposal.id,
        "source": "proposal_test",
        "answer": "proposed" if column == "proposed_p" else "current",
    }
    written = 0
    for hid, p in sorted(answers.items()):
        if hid not in conversations:
            continue
        db.add(
            Coding(
                code_id=code.id, highlight_id=hid, conversation_id=conversations[hid], is_ai_generated=True,
                ai_probability=p, status="suggested", created_by=get_config().user_id, ai_metadata=metadata,
            )
        )
        written += 1
    return written


def test_mismatch(db: Session, proposal: DriftProposal) -> str | None:
    """Why an accepted proposal's Jev test did not ask the question the code now reads, or None
    when it did: the test finished, the proposal was accepted unedited with every proposed
    part, and the code still reads as tested: the values it applied, and the proposal's `base`
    for the fields it didn't touch."""
    applied = dict(proposal.applied or {})
    if proposal.score_status != "done":
        return f"Proposal {proposal.id} has no finished Jev test."
    if applied.get("edited"):
        return f"Proposal {proposal.id} was edited when accepted, so the test doesn't match the code."
    if not all(f in applied for f in dict(proposal.proposed or {})):
        return f"Proposal {proposal.id} was only partly accepted, so the test doesn't match the code."
    code = db.get(Code, proposal.code_id)
    current = _base(db, code)
    tested = {**dict(proposal.base or {}), **applied}
    if any(current[f] != tested[f] for f in CODE_FIELDS + RULE_FIELDS if f in tested):
        return f"Code {code.id} has changed since proposal {proposal.id} was accepted."
    return None


def backfill_test_calls(db: Session, proposal_id: int, dry_run: bool = False) -> int:
    """For a proposal accepted before accepts wrote test calls: writes its Jev test's answers as
    the code's latest AI calls, as accept() now does. Refused (DecisionConflict) unless the
    proposal was accepted unedited with every proposed part, its test finished, nothing was
    written for it yet, and the code still has the values it applied. Returns the rows written
    (or that would be, with dry_run)."""
    with search_run._lock():
        proposal = get_proposal(db, proposal_id)
        applied = dict(proposal.applied or {})
        if proposal.status != "accepted":
            raise DecisionConflict(f"Proposal {proposal_id} is {proposal.status}, not accepted.")
        if "test_calls_written" in applied:
            raise DecisionConflict(f"Proposal {proposal_id} already had its test calls handled when accepted.")
        mismatch = test_mismatch(db, proposal)
        if mismatch is not None:
            raise DecisionConflict(mismatch)
        code = db.get(Code, proposal.code_id)
        written = _write_test_calls(db, proposal, code, "proposed_p")
        if dry_run:
            db.rollback()
            return written
        proposal.applied = {**applied, "test_calls_written": written}
        db.commit()
        return written


def accept(db: Session, proposal_id: int, parts: list[str], values: dict | None = None) -> DriftProposal:
    """Applies the accepted parts of a suggested proposal, with the researcher's `values`
    winning over `proposed`. Everything is checked before anything is written."""
    with search_run._lock():  # a score cannot start on this proposal mid-accept
        proposal = get_proposal(db, proposal_id)
        code = db.get(Code, proposal.code_id)
        if code.status != "ACTIVE":
            raise DecisionConflict(f"Code {code.id} is {code.status.lower()}; a proposal for it cannot be accepted.")
        if proposal.status != "suggested":
            raise DecisionConflict(f"Proposal {proposal_id} is {proposal.status}; only a suggested proposal can be accepted.")
        if proposal.score_status == "running":
            raise DecisionConflict(f"Proposal {proposal_id} is being tested with Jev; accept it when the test finishes.")
        parts = list(dict.fromkeys(parts))
        if not parts:
            raise DecisionInvalid("Choose at least one part to accept.")
        values = {k: v for k, v in (values or {}).items() if v is not None}
        accepted_fields = {f for p in parts for f in PART_FIELDS[p]}
        stray = sorted(set(values) - accepted_fields)
        if stray:
            raise DecisionInvalid(f"Values were given for parts not accepted: {', '.join(stray)}.")
        proposed = dict(proposal.proposed or {})
        for part in parts:
            if not any(f in values or f in proposed for f in PART_FIELDS[part]):
                raise DecisionInvalid(f"Proposal {proposal_id} has no {part} change to accept.")

        current = _base(db, code)
        final = {
            f: values[f] if f in values else proposed[f] if f in proposed else current[f]
            for f in CODE_FIELDS + RULE_FIELDS
            if f in accepted_fields
        }
        final = _check_values(db, code, final)
        for part in parts:
            if any(current[f] != proposal.base[f] for f in PART_FIELDS[part]):
                raise DecisionConflict(
                    f"The code's {part} changed after proposal {proposal_id} was drafted; "
                    f"field '{part}' no longer matches the proposal's starting point."
                )
        edited = any(final[f] != proposed.get(f, current[f]) for f in values)

        revision_ids = _apply(db, code.id, final, "proposal", proposal.id)
        # The test's answers become the latest calls only when the code now reads exactly as tested.
        tested_as_applied = (
            proposal.score_status == "done" and not edited and set(parts) == _proposed_parts(proposed)
        )
        written = _write_test_calls(db, proposal, code, "proposed_p") if tested_as_applied else 0
        proposal.status = "accepted"
        proposal.applied = {**final, "edited": edited, "revision_ids": revision_ids, "test_calls_written": written}
        proposal.decided_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(proposal)
        return proposal


def dismiss(db: Session, proposal_id: int) -> DriftProposal:
    with search_run._lock():  # a score cannot start on this proposal mid-dismiss
        proposal = get_proposal(db, proposal_id)
        if proposal.status != "suggested":
            raise DecisionConflict(f"Proposal {proposal_id} is {proposal.status}; only a suggested proposal can be dismissed.")
        if proposal.score_status == "running":
            raise DecisionConflict(f"Proposal {proposal_id} is being tested with Jev; dismiss it when the test finishes.")
        proposal.status = "dismissed"
        proposal.decided_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(proposal)
        return proposal


def rollback(db: Session, proposal_id: int) -> DriftProposal:
    """Restores the `base` values of the code's newest accepted proposal, provided nothing
    the proposal applied has been changed since."""
    with search_run._lock():  # a score of this code cannot start mid-rollback
        proposal = get_proposal(db, proposal_id)
        newest = db.scalars(
            select(DriftProposal)
            .where(DriftProposal.code_id == proposal.code_id, DriftProposal.status == "accepted")
            .order_by(DriftProposal.id.desc())
            .limit(1)
        ).first()
        if newest is None or newest.id != proposal.id:
            raise DecisionConflict(
                f"Proposal {proposal_id} is {proposal.status}; only the code's newest accepted proposal can be rolled back."
            )
        running = db.scalars(
            select(DriftProposal.id).where(
                DriftProposal.code_id == proposal.code_id, DriftProposal.score_status == "running"
            )
        ).first()
        if running is not None:
            raise DecisionConflict(
                f"Proposal {running} for this code is being tested with Jev; roll back when the test finishes."
            )
        applied = dict(proposal.applied or {})
        code = db.get(Code, proposal.code_id)
        current = _base(db, code)
        restore: dict = {}
        for part, fields in PART_FIELDS.items():
            if not all(f in applied for f in fields):
                continue
            if any(current[f] != applied[f] for f in fields):
                raise DecisionConflict(
                    f"The code's {part} was changed after proposal {proposal_id} was accepted; "
                    f"field '{part}' no longer matches what the proposal applied."
                )
            restore.update({f: proposal.base[f] for f in fields})
        if "name" in restore and restore["name"].strip().casefold() in _taken_names(db, code):
            raise DecisionConflict(f"Another active code is now named {restore['name']!r}; field 'name' cannot be restored.")

        revision_ids = _apply(db, code.id, restore, "rollback", proposal.id)
        restored = (
            _write_test_calls(db, proposal, code, "current_p", only_if_latest=True)
            if applied.get("test_calls_written")
            else 0
        )
        proposal.status = "rolled_back"
        proposal.applied = {**applied, "rollback_revision_ids": revision_ids, "rollback_calls_written": restored}
        proposal.decided_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(proposal)
        return proposal
