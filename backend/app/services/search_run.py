from __future__ import annotations

import hashlib
import logging
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_config
from ..db import CorticoSession, TaggingSession
from ..models import Code, CodeExemplar, Coding, DriftProposal, RunHighlight, SearchRun
from ..models_cortico import Highlight
from ..tenant import start_thread, tenant_key
from . import completion, embeddings, marks, rules
from .embeddings import rank_candidates
from .jev import (
    MAX_HUMAN_EXAMPLES,
    HttpJevClient,
    JevClient,
    JevError,
    build_instructions,
    build_request,
    parse_noul,
)

log = logging.getLogger(__name__)

Rank = Callable[[int], list[int]]

# A request refused with one of these will be refused again, so the run stops at once.
FATAL_JEV_STATUSES = frozenset({400, 401, 403})
# Batches in which every request failed (after the client's retries) before the run stops.
MAX_CONSECUTIVE_FAILED_BATCHES = 3


class RunConflict(RuntimeError):
    pass


class ScopeCodeNotFound(LookupError):
    pass


class RunNotFound(LookupError):
    pass


@dataclass(frozen=True)
class _CodeSnapshot:
    id: int
    threshold: float
    instructions: str
    instructions_hash: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _human_examples(
    db_t: Session,
    code_id: int,
    texts: dict[int, str],
    exclude_highlight: int | None = None,
    skip: set[int] = frozenset(),
) -> tuple[list[str], list[str]]:
    """Texts of the newest highlights whose latest human coding for the code is applied or
    not_applied, newest first, leaving out exclude_highlight, facilitator turns and `skip`."""
    rows = db_t.execute(
        select(Coding.highlight_id, Coding.status)
        .where(Coding.code_id == code_id, Coding.is_ai_generated.is_(False))
        .order_by(Coding.id.desc())
    ).all()
    latest: dict[int, str] = {}
    for hid, status in rows:
        latest.setdefault(hid, status)
    latest.pop(exclude_highlight, None)
    for hid in marks.facilitator_ids(db_t) | skip:
        latest.pop(hid, None)
    accepted = [texts[h] for h, s in latest.items() if s == "applied" and h in texts]
    rejected = [texts[h] for h, s in latest.items() if s == "not_applied" and h in texts]
    return accepted[:MAX_HUMAN_EXAMPLES], rejected[:MAX_HUMAN_EXAMPLES]


def code_instructions(
    db_t: Session,
    code: Code,
    texts: dict[int, str],
    exclude_highlight: int | None = None,
    override: dict | None = None,
) -> str:
    """The Noul instructions Jev sees for the code now. `texts` maps highlight_id to text and
    must cover the code's human-judged highlights. `override` is shaped like a drift proposal's
    `proposed` (any of name, definition, threshold, include, exclude); its keys win over the
    code's current values. Threshold is not part of the text. Starred highlights are always
    "fits" examples, after the imported exemplars; the newest edge cases are borderline examples."""
    override = override or {}
    exemplars = list(
        db_t.scalars(select(CodeExemplar).where(CodeExemplar.code_id == code.id).order_by(CodeExemplar.id))
    )
    facilitator = marks.facilitator_ids(db_t)
    starred_ids = [
        h for h in marks.starred_ids(db_t, code.id) if h != exclude_highlight and h not in facilitator and h in texts
    ]
    # Oldest stars first, so lowering the config limit keeps the earliest ones.
    starred_ids = starred_ids[: get_config().jev.max_starred_examples]
    starred = [texts[h] for h in starred_ids]
    all_edge_ids = marks.edge_case_ids(db_t, code.id)
    edge_ids = [h for h in all_edge_ids if h != exclude_highlight and h not in facilitator and h in texts]
    # Newest edge cases, so each new one shows Jev the current boundary. Older ones are not
    # ordinary accepted examples either: an edge case is a weak yes.
    edge_max = get_config().jev.max_edge_examples
    edge_ids = edge_ids[-edge_max:] if edge_max > 0 else []
    accepted, rejected = _human_examples(
        db_t, code.id, texts, exclude_highlight, skip=set(starred_ids) | set(all_edge_ids)
    )
    include, exclude = rules.current_rules(db_t, code.id)
    return build_instructions(
        code,
        exemplars,
        accepted,
        rejected,
        starred=starred,
        boundary=[texts[h] for h in edge_ids],
        include=override.get("include", include),
        exclude=override.get("exclude", exclude),
        name=override.get("name"),
        definition=override.get("definition"),
    )


def _snapshot(db_t: Session, code: Code, texts: dict[int, str]) -> _CodeSnapshot:
    instructions = code_instructions(db_t, code, texts)
    return _CodeSnapshot(
        id=code.id,
        threshold=code.threshold,
        instructions=instructions,
        instructions_hash=hashlib.sha256(instructions.encode()).hexdigest(),
    )


def _human_judged(db_t: Session, code_ids: list[int]) -> dict[int, set[int]]:
    """Highlights with any human coding, per code."""
    judged: dict[int, set[int]] = {c: set() for c in code_ids}
    for code_id, hid in db_t.execute(
        select(Coding.code_id, Coding.highlight_id).where(
            Coding.is_ai_generated.is_(False), Coding.code_id.in_(code_ids)
        )
    ):
        judged[code_id].add(hid)
    return judged


def _queue(
    ranked: list[int],
    pool: list[int],
    excluded: set[int],
    random_every: int,
    rng: random.Random,
) -> Iterator[tuple[int, str, int]]:
    """(highlight_id, picked_by, position), 1-based. Every `random_every`-th slot is a random
    highlight; when one source runs out the other fills its slots."""
    shuffled = list(pool)
    rng.shuffle(shuffled)
    sources = {"similarity": iter(ranked), "random": iter(shuffled)}
    used = set(excluded)

    def take(kind: str) -> int | None:
        for hid in sources[kind]:
            if hid not in used:
                used.add(hid)
                return hid
        return None

    position = 0
    while True:
        position += 1
        first = "random" if random_every and position % random_every == 0 else "similarity"
        second = "similarity" if first == "random" else "random"
        for kind in (first, second):
            hid = take(kind)
            if hid is not None:
                yield hid, kind, position
                break
        else:
            return


SAMPLE = "sample"
FIND_MORE = "find_more"
BULK = "bulk"


def run_kind(scope_code_id: int | None) -> str:
    return SAMPLE if scope_code_id is None else FIND_MORE


def create_run(
    db_t: Session,
    scope_code_id: int | None,
    rescore_of: int | None = None,
    bulk: bool = False,
    after_proposal: int | None = None,
    fresh_sample: bool = False,
) -> int:
    """With rescore_of (a sample run id), creates a sample rerun for the one code scope_code_id:
    stored with no scope code and kind "sample", so it becomes that code's current sample and
    no other code's. With bulk, creates a bulk run for scope_code_id: no scope code, kind
    "bulk", the code in summary["code_id"]. With fresh_sample, creates a fresh sample run for
    the one code scope_code_id: no scope code, kind "sample", summary["code_id"] and no
    rescore_of, so it too becomes that code's current sample only. A rerun also asks every
    judged highlight of the code (`_rerun_targets`); with after_proposal it records the accepted
    proposal's id and leaves out highlights that already have a call on the new wording."""
    if bulk:
        summary = {"kind": BULK, "code_id": scope_code_id}
        scope_code_id = None
    elif fresh_sample:
        summary = {"kind": SAMPLE, "code_id": scope_code_id}
        scope_code_id = None
    elif rescore_of is not None:
        summary = {"kind": SAMPLE, "code_id": scope_code_id, "rescore_of": rescore_of, "rescore_judged": True}
        pool = pool_run_id(db_t)
        if pool is not None:
            summary["pool_run"] = pool
        if after_proposal is not None:
            summary["after_proposal"] = after_proposal
        scope_code_id = None
    else:
        summary = {"kind": run_kind(scope_code_id)}
    run = SearchRun(
        scope_code_id=scope_code_id, status="running", requests=0, tokens_used=0, summary=summary,
    )
    db_t.add(run)
    db_t.commit()
    return run.id


def run_search(
    db_c: Session,
    db_t: Session,
    run_id: int,
    client: JevClient,
    rng: random.Random,
    rank: Rank = rank_candidates,
) -> None:
    """Runs an existing `running` SearchRun: a bulk run when its kind is bulk, a sample rerun
    when it has rescore_of, a one-code sample run when it has a code_id but no rescore_of, a
    sample run when it has no scope code, else a find-more run for
    that code. On any error the run is marked failed, rows already committed stay, and the
    error is re-raised."""
    try:
        run = db_t.get(SearchRun, run_id)
        rescore_of = (run.summary or {}).get("rescore_of")
        if (run.summary or {}).get("kind") == BULK:
            _bulk(db_c, db_t, run_id, run.summary["code_id"], client)
        elif rescore_of is not None:
            _rescore_sample(db_c, db_t, run_id, run.summary["code_id"], rescore_of, client)
        elif (run.summary or {}).get("kind") == SAMPLE and (run.summary or {}).get("code_id") is not None:
            _code_sample(db_c, db_t, run_id, run.summary["code_id"], client, rng)
        elif run.scope_code_id is None:
            _sample(db_c, db_t, run_id, client, rng)
        else:
            _find_more(db_c, db_t, run_id, run.scope_code_id, client, rng, rank)
    except Exception as exc:
        db_t.rollback()
        run = db_t.get(SearchRun, run_id)
        run.status = "failed"
        run.finished_at = _now()
        run.summary = {**(run.summary or {}), "error": f"{type(exc).__name__}: {exc}"}
        db_t.commit()
        raise


def corpus(db_c: Session) -> dict[int, tuple[str, int]]:
    """highlight_id -> (text, conversation_id) for every snapshot highlight, in id order."""
    return {
        hid: (text, conversation_id)
        for hid, text, conversation_id in db_c.execute(
            select(Highlight.id, Highlight.text, Highlight.conversation_id).order_by(Highlight.id)
        )
    }


class _Judging:
    """The request and write loop both run kinds share: one Jev request per highlight against
    every active code, one AI coding row per answer, a commit per highlight, and the failure
    rules. `summarize` builds the run's summary from this object."""

    def __init__(
        self,
        db_c: Session,
        db_t: Session,
        run_id: int,
        client: JevClient,
        pool: ThreadPoolExecutor,
        extra_code_ids: list[int],
        summarize: Callable[[_Judging], dict],
        only_code_ids: list[int] | None = None,
    ) -> None:
        config = get_config()
        self.db_t, self.run_id, self.client, self.pool = db_t, run_id, client, pool
        self.model, self.user_id = config.jev.model, config.user_id
        self.summarize = summarize
        self.highlights = corpus(db_c)
        # Facilitator turns are never sampled or searched.
        facilitator = marks.facilitator_ids(db_t)
        self.all_ids = [h for h in self.highlights if h not in facilitator]
        texts = {hid: text for hid, (text, _) in self.highlights.items()}
        # Snapshotted once; codes retired mid-run keep being judged and written under these ids.
        # All-codes requests leave out complete codes, except a find-more run's scope code.
        skip = completion.complete_code_ids(db_t) - set(extra_code_ids) if only_code_ids is None else set()
        judge = [
            _snapshot(db_t, c, texts)
            for c in embeddings.current_active_codes(db_t)
            if (only_code_ids is None or c.id in only_code_ids) and c.id not in skip
        ]
        self.by_id = {s.id: s for s in judge}
        self.judge_ids = [s.id for s in judge]
        self.questions = [(s.id, s.instructions) for s in judge]
        counted = sorted(set(self.judge_ids) | set(extra_code_ids))
        self.human_judged = _human_judged(db_t, counted)
        # Positives credit only highlights not already human-judged for the code.
        self.positives = {c: 0 for c in counted}
        # Highlights Jev answered for the code in this run.
        self.answered = {c: 0 for c in counted}
        self.missing_answers = 0
        self.failed_requests = 0
        self.failed_batches = 0
        self.requests = 0
        self.tokens = 0

    def save(self) -> None:
        run = self.db_t.get(SearchRun, self.run_id)
        run.requests, run.tokens_used, run.summary = self.requests, self.tokens, self.summarize(self)
        self.db_t.commit()

    def judge_batch(self, hids: list[int]) -> None:
        futures = [
            self.pool.submit(
                self.client.judge,
                build_request({"id": hid, "text": self.highlights[hid][0]}, self.questions, self.model),
            )
            for hid in hids
        ]
        error: JevError | None = None
        batch_failures = 0
        for hid, future in zip(hids, futures):
            try:
                response = future.result()
            except JevError as exc:
                if exc.status in FATAL_JEV_STATUSES:
                    raise
                log.warning("Run %s: Jev request for highlight %s failed: %s", self.run_id, hid, exc)
                error = exc
                batch_failures += 1
                self.failed_requests += 1
                continue
            self.requests += 1
            self.tokens += int((response.get("usage") or {}).get("input_tokens") or 0)
            probabilities, missing = parse_noul(response, self.judge_ids)
            self.missing_answers += len(missing)
            for code_id, p in probabilities.items():
                snap = self.by_id[code_id]
                self.db_t.add(
                    Coding(
                        code_id=code_id, highlight_id=hid,
                        conversation_id=self.highlights[hid][1],
                        is_ai_generated=True, ai_probability=p, status="suggested",
                        created_by=self.user_id, run_id=self.run_id,
                        ai_metadata={
                            "model": self.model,
                            "run_id": self.run_id,
                            "question_instructions_hash": snap.instructions_hash,
                        },
                    )
                )
                self.answered[code_id] += 1
                if p >= snap.threshold and hid not in self.human_judged[code_id]:
                    self.positives[code_id] += 1
            self.save()
        self.failed_batches = self.failed_batches + 1 if batch_failures == len(hids) else 0
        if batch_failures:
            self.save()
        if self.failed_batches >= MAX_CONSECUTIVE_FAILED_BATCHES:
            raise error

    def finish(self) -> None:
        run = self.db_t.get(SearchRun, self.run_id)
        run.status = "done"
        run.finished_at = _now()
        self.save()


def _counts(j: _Judging) -> dict:
    return {"missing_answers": j.missing_answers, "failed_requests": j.failed_requests}


def draw_sample(all_ids: list[int], size: int, rng: random.Random) -> list[int]:
    return rng.sample(all_ids, min(size, len(all_ids)))


def pool_run_id(db_t: Session) -> int | None:
    """The run that set the sample pool of the current codebook: the oldest sample run started
    since the codebook was imported that drew its own highlights (no `rescore_of`) and has
    answered any. None before that run, so a new codebook starts a new pool."""
    from ..models import Codebook

    imported_at = db_t.scalar(select(Codebook.imported_at).order_by(Codebook.id.desc()).limit(1))
    if imported_at is None:
        return None
    runs = db_t.execute(
        select(SearchRun.id, SearchRun.summary)
        .where(SearchRun.scope_code_id.is_(None), SearchRun.started_at >= imported_at)
        .order_by(SearchRun.id)
    )
    for run_id, summary in runs:
        summary = summary or {}
        if summary.get("kind") != SAMPLE or summary.get("rescore_of") is not None:
            continue
        if db_t.scalar(select(Coding.id).where(Coding.run_id == run_id, Coding.is_ai_generated.is_(True)).limit(1)):
            return run_id
    return None


def run_highlight_ids(db_t: Session, run_id: int) -> list[int]:
    """Every highlight a run's AI rows answered, for any code, in the order first answered."""
    return list(
        dict.fromkeys(
            db_t.scalars(
                select(Coding.highlight_id)
                .where(Coding.run_id == run_id, Coding.is_ai_generated.is_(True))
                .order_by(Coding.id)
            )
        )
    )


def _pool_or_draw(db_t: Session, all_ids: list[int], size: int, rng: random.Random) -> list[int]:
    """Every sample asks about the same highlights: the pool, less what is no longer allowed
    (facilitator turns); a fresh draw only before the pool exists."""
    pool = pool_run_id(db_t)
    if pool is None:
        return draw_sample(all_ids, size, rng)
    allowed = set(all_ids)
    return [h for h in run_highlight_ids(db_t, pool) if h in allowed]


def _sample(db_c: Session, db_t: Session, run_id: int, client: JevClient, rng: random.Random) -> None:
    """Judges the sample pool (`_pool_or_draw`; the first run draws `search.sample_size` random
    highlights and sets it) against every active code. Writes no
    run_highlight rows; the run's highlights are its AI coding rows. A code is listed in the
    summary only once Jev has answered for it."""
    cfg = get_config().search

    def summarize(j: _Judging) -> dict:
        return {
            "kind": SAMPLE,
            "codes": {
                str(c): {
                    "positives": j.positives[c],
                    "tries": j.answered[c],
                    "few": j.positives[c] < cfg.hard_to_find_below,
                }
                for c in j.judge_ids
                if j.answered[c] > 0
            },
            **_counts(j),
        }

    with ThreadPoolExecutor(max_workers=max(1, cfg.jev_concurrency)) as pool:
        judging = _Judging(db_c, db_t, run_id, client, pool, [], summarize)
        sample = _pool_or_draw(db_t, judging.all_ids, cfg.sample_size, rng)
        size = max(1, cfg.jev_concurrency)
        for start in range(0, len(sample), size):
            judging.judge_batch(sample[start : start + size])
        judging.finish()


def _code_sample(
    db_c: Session, db_t: Session, run_id: int, code_id: int, client: JevClient, rng: random.Random
) -> None:
    """Judges the sample pool (`_pool_or_draw`) for one code only, complete or not, so it
    becomes that code's current sample and leaves other codes' samples alone."""
    cfg = get_config().search

    def summarize(j: _Judging) -> dict:
        return {
            "kind": SAMPLE,
            "code_id": code_id,
            "codes": {
                str(code_id): {
                    "positives": j.positives[code_id],
                    "tries": j.answered[code_id],
                    "few": j.positives[code_id] < cfg.hard_to_find_below,
                }
            }
            if j.answered.get(code_id)
            else {},
            **_counts(j),
        }

    with ThreadPoolExecutor(max_workers=max(1, cfg.jev_concurrency)) as pool:
        judging = _Judging(db_c, db_t, run_id, client, pool, [code_id], summarize, only_code_ids=[code_id])
        sample = _pool_or_draw(db_t, judging.all_ids, cfg.sample_size, rng)
        size = max(1, cfg.jev_concurrency)
        for start in range(0, len(sample), size):
            judging.judge_batch(sample[start : start + size])
        judging.finish()


def root_sample_run_id(db_t: Session, run_id: int) -> int:
    """The deck's shuffle seed: the pool run for a rerun on the pool (`pool_run`), else the
    sample run a chain of reruns (`rescore_of`) started from; the run itself when it is no
    rerun."""
    seen = {run_id}
    while True:
        run = db_t.get(SearchRun, run_id)
        if run is not None and (run.summary or {}).get("pool_run") is not None:
            return run.summary["pool_run"]
        source = (run.summary or {}).get("rescore_of") if run is not None else None
        if source is None or source in seen:
            return run_id
        seen.add(source)
        run_id = source


def sample_highlight_ids(db_t: Session, run_id: int, code_id: int) -> list[int]:
    """The highlights a sample run answered for the code, in judging order. A rerun after an
    accept stands for its whole source sample: one that skipped judged highlights (older runs,
    `skip_judged`) must, so those stay in the review, and one that also asked judged highlights
    outside the sample (`rescore_judged`) must not add them to it."""
    summary = (db_t.get(SearchRun, run_id).summary or {})
    if summary.get("pool_run") is not None:
        return run_highlight_ids(db_t, summary["pool_run"])
    if (summary.get("skip_judged") or summary.get("rescore_judged")) and summary.get("rescore_of") is not None:
        return sample_highlight_ids(db_t, summary["rescore_of"], code_id)
    return list(
        dict.fromkeys(
            db_t.scalars(
                select(Coding.highlight_id)
                .where(Coding.run_id == run_id, Coding.code_id == code_id, Coding.is_ai_generated.is_(True))
                .order_by(Coding.id)
            )
        )
    )


def _rescore_sample(
    db_c: Session, db_t: Session, run_id: int, code: int, rescore_of: int, client: JevClient
) -> None:
    """Asks Jev about one code only, on the highlights sample run `rescore_of` answered for it,
    under the code's current definition, rules and examples. Human judgments are untouched.
    A rerun started by an accepted proposal (summary rescore_judged) asks `_rerun_targets`
    instead."""
    cfg = get_config().search
    flags = {
        k: v
        for k, v in (db_t.get(SearchRun, run_id).summary or {}).items()
        if k in ("skip_judged", "rescore_judged", "after_proposal", "pool_run")
    }

    def summarize(j: _Judging) -> dict:
        return {
            "kind": SAMPLE,
            "code_id": code,
            "rescore_of": rescore_of,
            **flags,
            "codes": {
                str(code): {
                    "positives": j.positives[code],
                    "tries": j.answered[code],
                    "few": j.positives[code] < cfg.hard_to_find_below,
                }
            }
            if j.answered.get(code)
            else {},
            **_counts(j),
        }

    with ThreadPoolExecutor(max_workers=max(1, cfg.jev_concurrency)) as pool:
        judging = _Judging(db_c, db_t, run_id, client, pool, [code], summarize, only_code_ids=[code])
        allowed = set(judging.all_ids)
        if flags.get("rescore_judged"):
            targets = _rerun_targets(
                db_t, code, rescore_of, skip_current=flags.get("after_proposal") is not None, pool_run=flags.get("pool_run")
            )
        else:
            targets = sample_highlight_ids(db_t, rescore_of, code)
        sample = [h for h in targets if h in allowed]
        size = max(1, cfg.jev_concurrency)
        for start in range(0, len(sample), size):
            judging.judge_batch(sample[start : start + size])
        judging.finish()


def _bulk(db_c: Session, db_t: Session, run_id: int, code: int, client: JevClient) -> None:
    """Asks Jev about one code only, for every highlight that is not a facilitator turn, has no
    human coding for the code, and has no AI row from this run yet (so a resumed run asks only
    what is left). Request and failure counts carry over from the run's earlier passes;
    `answered` and `positives` are recounted from its rows, and `total` is answered plus what
    is left. Stops between batches once the run's cancel event is set. The first finish is kept
    in `first_finished_at`, which a resume never overwrites (the corrections baseline)."""
    cfg = get_config().search
    cancelled = _cancel.setdefault(_key(run_id), threading.Event())
    run = db_t.get(SearchRun, run_id)
    before = run.summary or {}
    earlier = {
        hid: p
        for hid, p in db_t.execute(
            select(Coding.highlight_id, Coding.ai_probability).where(
                Coding.run_id == run_id, Coding.code_id == code, Coding.is_ai_generated.is_(True)
            )
        )
    }
    answered_before = set(earlier)
    total = len(answered_before)
    positives_before = 0

    def summarize(j: _Judging) -> dict:
        return {
            "kind": BULK,
            "code_id": code,
            "total": total,
            "answered": len(answered_before) + j.answered[code],
            "positives": positives_before + j.positives[code],
            **_counts(j),
            **({"first_finished_at": before["first_finished_at"]} if "first_finished_at" in before else {}),
        }

    try:
        with ThreadPoolExecutor(max_workers=max(1, cfg.jev_concurrency)) as pool:
            judging = _Judging(db_c, db_t, run_id, client, pool, [code], summarize, only_code_ids=[code])
            judging.requests, judging.tokens = run.requests, run.tokens_used
            judging.missing_answers = before.get("missing_answers", 0)
            judging.failed_requests = before.get("failed_requests", 0)
            skip = judging.human_judged[code] | answered_before
            # Recounted at the code's current threshold, so a threshold edit before a resume counts.
            threshold = db_t.get(Code, code).threshold
            positives_before = sum(
                1 for hid, p in earlier.items() if p >= threshold and hid not in judging.human_judged[code]
            )
            todo = [h for h in judging.all_ids if h not in skip]
            total += len(todo)
            judging.save()
            size = max(1, cfg.jev_concurrency)
            for start in range(0, len(todo), size):
                if cancelled.is_set():
                    run = db_t.get(SearchRun, run_id)
                    run.status, run.finished_at = "cancelled", _now()
                    judging.save()
                    return
                judging.judge_batch(todo[start : start + size])
            judging.finish()
            run = db_t.get(SearchRun, run_id)
            if "first_finished_at" not in (run.summary or {}):
                run.summary = {**run.summary, "first_finished_at": run.finished_at.isoformat()}
                db_t.commit()
    finally:
        _drop_cancel(run_id, cancelled)


def _find_more(
    db_c: Session,
    db_t: Session,
    run_id: int,
    code: int,
    client: JevClient,
    rng: random.Random,
    rank: Rank,
) -> None:
    """Walks the code's candidates (similarity order, every `random_every`-th slot random)
    until `target_positives` or `max_tries_per_code`."""
    cfg = get_config().search
    random_every = round(1 / cfg.random_share) if cfg.random_share > 0 else 0
    tries = 0

    def summarize(j: _Judging) -> dict:
        return {
            "kind": FIND_MORE,
            "codes": {
                str(code): {
                    "positives": j.positives[code],
                    "tries": tries,
                    "hard_to_find": j.positives[code] < cfg.hard_to_find_below,
                }
            },
            **_counts(j),
        }

    with ThreadPoolExecutor(max_workers=max(1, cfg.jev_concurrency)) as pool:
        judging = _Judging(db_c, db_t, run_id, client, pool, [code], summarize)
        excluded = judging.human_judged[code] | (set(judging.highlights) - set(judging.all_ids))
        queue = _queue(rank(code), judging.all_ids, excluded, random_every, rng)
        while judging.positives[code] < cfg.target_positives and tries < cfg.max_tries_per_code:
            size = min(cfg.jev_concurrency, cfg.max_tries_per_code - tries)
            batch = [item for _, item in zip(range(size), queue)]
            if not batch:
                break
            for hid, picked_by, position in batch:
                tries += 1
                db_t.add(
                    RunHighlight(
                        run_id=run_id, target_code_id=code, highlight_id=hid,
                        picked_by=picked_by, position=position,
                    )
                )
            db_t.commit()
            judging.judge_batch([hid for hid, _, _ in batch])
        judging.finish()


# In-memory run state is per tester (tenant_key()), because run ids repeat across tester schemas.
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_threads: dict[tuple[str, int], threading.Thread] = {}
# A bulk run's cancel event, from its start (or resume) until its thread ends.
_cancel: dict[tuple[str, int], threading.Event] = {}


def _lock() -> threading.Lock:
    """Guards check-and-start of the current tester's Jev jobs (search runs and drift proposal
    scores), so at most one runs at a time per tester."""
    key = tenant_key()
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _key(run_id: int) -> tuple[str, int]:
    return tenant_key(), run_id


def _drop_cancel(run_id: int, event: threading.Event | None) -> None:
    """Removes the run's cancel event only if it is still this one: a resume may already have
    registered a new event for the same run."""
    if event is not None and _cancel.get(_key(run_id)) is event:
        del _cancel[_key(run_id)]


def _utc_naive(at: datetime) -> datetime:
    """SQLite returns naive UTC; a row still in the session may hold an aware time."""
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


def serialize_run(run: SearchRun) -> dict:
    return {
        "id": run.id,
        "scope_code_id": run.scope_code_id,
        "status": run.status,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "requests": run.requests,
        "tokens_used": run.tokens_used,
        "summary": run.summary,
    }


def newest_bulk_runs(db_t: Session) -> dict[int, SearchRun]:
    """code_id -> the code's newest bulk run, in any status, current or not."""
    out: dict[int, SearchRun] = {}
    for run in db_t.scalars(
        select(SearchRun).where(SearchRun.scope_code_id.is_(None)).order_by(SearchRun.id.desc())
    ):
        summary = run.summary or {}
        if summary.get("kind") == BULK:
            out.setdefault(summary.get("code_id"), run)
    return out


def is_current(run: SearchRun, changed_at: datetime | None) -> bool:
    """Whether a bulk run started at or after the code's last name, definition or rules change."""
    return changed_at is None or _utc_naive(run.started_at) >= _utc_naive(changed_at)


def current_bulk_run(db_t: Session, code_id: int) -> SearchRun | None:
    """The newest bulk run for the code (any status) started at or after the code's last name,
    definition or rules change; with no change since import, the newest bulk run."""
    from .bulk_unlock import last_change_at

    run = newest_bulk_runs(db_t).get(code_id)
    return run if run is not None and is_current(run, last_change_at(db_t, code_id)) else None


def check_no_jev_job(db_t: Session) -> None:
    """Raises RunConflict while a search run or a proposal score is running. Call it under
    _lock()."""
    if db_t.scalars(select(SearchRun.id).where(SearchRun.status == "running")).first() is not None:
        raise RunConflict("A search run is already running.")
    if db_t.scalars(select(DriftProposal.id).where(DriftProposal.score_status == "running")).first() is not None:
        raise RunConflict("A proposal score with Jev is running.")


def _check_can_start(db_c: Session, db_t: Session, scope_code_id: int | None) -> None:
    """A sample run (no scope code) needs an active code that is not complete, since complete
    codes are left out of its requests; a find-more run always asks its scope code, and also
    needs that code's query embedding and every highlight embedded, because it ranks by
    similarity."""
    check_no_jev_job(db_t)
    active = {c.id for c in embeddings.current_active_codes(db_t)}
    if scope_code_id is None:
        if not active:
            raise RunConflict("The current codebook has no active codes.")
        if active <= completion.complete_code_ids(db_t):
            raise RunConflict("every active code is complete")
        return
    if db_t.get(Code, scope_code_id) is None:
        raise ScopeCodeNotFound(f"Code {scope_code_id} does not exist.")
    if scope_code_id not in active:
        raise RunConflict(f"Code {scope_code_id} is not an active code of the current codebook.")
    bulk = current_bulk_run(db_t, scope_code_id)
    summary = (bulk.summary or {}) if bulk is not None else {}
    if bulk is not None and bulk.status == "done" and summary.get("answered", 0) >= summary.get("total", 0):
        raise RunConflict("every highlight already has a Jev call")
    if scope_code_id in embeddings.stale_code_ids(db_t):
        raise RunConflict(f"Code {scope_code_id} has no current query embedding; embed highlights and codes first.")
    est = embeddings.estimate(db_c, db_t)
    if est["highlights_embedded"] < est["highlights_total"]:
        raise RunConflict(
            f"{est['highlights_total'] - est['highlights_embedded']} highlights are not embedded; "
            "embed highlights and codes first."
        )


def _check_one_code(db_t: Session, code_id: int) -> None:
    """A one-code sample run or rerun needs no other Jev job and an active code."""
    check_no_jev_job(db_t)
    if db_t.get(Code, code_id) is None:
        raise ScopeCodeNotFound(f"Code {code_id} does not exist.")
    if not _active(db_t, code_id):
        raise RunConflict(f"Code {code_id} is not an active code of the current codebook.")


def _check_can_rescore(db_t: Session, code_id: int) -> int:
    """A sample rerun needs an active code with a current sample; returns that sample's run id."""
    from .judgments import latest_sample_run_id

    _check_one_code(db_t, code_id)
    sample_run_id = latest_sample_run_id(db_t, code_id)
    if sample_run_id is None:
        raise RunConflict(f"Code {code_id} has no sample to rerun; start a sample run first.")
    return sample_run_id


def start_run(scope_code_id: int | None, rescore_sample: bool = False, fresh_sample: bool = False) -> int:
    """Creates a running SearchRun (a sample run when scope_code_id is None; with rescore_sample,
    a rerun of that code's current sample for that code only; with fresh_sample, a fresh random
    sample for that code only) and runs it on a daemon thread with its own sessions."""
    if (rescore_sample or fresh_sample) and scope_code_id is None:
        raise ValueError("A one-code sample run needs a code.")
    if rescore_sample and fresh_sample:
        raise ValueError("Choose a sample rerun or a fresh sample, not both.")
    with _lock():
        with CorticoSession() as db_c, TaggingSession() as db_t:
            if fresh_sample:
                _check_one_code(db_t, scope_code_id)
                run_id = create_run(db_t, scope_code_id, fresh_sample=True)
            elif rescore_sample:
                rescore_of = _check_can_rescore(db_t, scope_code_id)
                run_id = create_run(db_t, scope_code_id, rescore_of=rescore_of)
            else:
                _check_can_start(db_c, db_t, scope_code_id)
                run_id = create_run(db_t, scope_code_id)
        _launch(run_id)
    return run_id


def _judged_ids(db_t: Session, code_id: int) -> set[int]:
    """Highlights whose newest row for the code is or follows a human verdict."""
    from .judgments import latest_by_pair

    return {hid for (_, hid), latest in latest_by_pair(db_t, [code_id]).items() if latest.human is not None}


def _rerun_targets(
    db_t: Session, code_id: int, rescore_of: int, skip_current: bool, pool_run: int | None
) -> list[int]:
    """What a sample rerun asks Jev about: the sample pool (`pool_run`'s highlights, so a code
    that drew its own sample moves onto the pool), or without one the source sample, in its
    order; then every other
    highlight with a human verdict for the code, by id, so earlier verdicts (corrected misses,
    "+ add code" tags) get a call on the current wording and count in agreement. Leaves out
    facilitator turns; with skip_current (the rerun after an accept), also highlights that
    already have a call written since the code's last change (an accept exactly as tested
    writes those). "Rerun sample" asks again regardless, since that is its point."""
    from .bulk_unlock import last_change_at

    sample = run_highlight_ids(db_t, pool_run) if pool_run is not None else sample_highlight_ids(db_t, rescore_of, code_id)
    in_sample = set(sample)
    ids = sample + sorted(h for h in _judged_ids(db_t, code_id) if h not in in_sample)
    skip = marks.facilitator_ids(db_t)
    if skip_current:
        current = select(Coding.highlight_id).where(
            Coding.code_id == code_id, Coding.is_ai_generated.is_(True), Coding.ai_probability.is_not(None)
        )
        since = last_change_at(db_t, code_id)
        if since is not None:
            current = current.where(Coding.created_at >= since)
        skip = skip | set(db_t.scalars(current))
    return [h for h in ids if h not in skip]


def start_rerun_after_accept(code_id: int, proposal_id: int) -> dict:
    """After a proposal changed the code's name, definition or rules: reruns the code's current
    sample for that code, and asks about every judged highlight of the code too
    (`_rerun_targets`). Returns {"started": True, "run_id"} or {"started": False, "reason"}; never
    raises a conflict, because the accept has already been saved."""
    with _lock():
        with TaggingSession() as db_t:
            try:
                rescore_of = _check_can_rescore(db_t, code_id)
            except (RunConflict, ScopeCodeNotFound) as exc:
                return {"started": False, "reason": str(exc)}
            left = _rerun_targets(db_t, code_id, rescore_of, skip_current=True, pool_run=pool_run_id(db_t))
            if not left:
                return {
                    "started": False,
                    "reason": "Every sample and judged highlight already has a Jev call on the new wording.",
                }
            run_id = create_run(db_t, code_id, rescore_of=rescore_of, after_proposal=proposal_id)
        _launch(run_id)
    return {"started": True, "run_id": run_id, "highlights": len(left)}


def _launch(run_id: int, bulk: bool = False) -> None:
    """Starts the run's thread. Call it under _lock(), after the run is marked running."""
    if bulk:
        _cancel[_key(run_id)] = threading.Event()
    _threads[_key(run_id)] = start_thread(_background, args=(run_id,), name=f"search-run-{run_id}")


def _active(db_t: Session, code_id: int) -> bool:
    return code_id in {c.id for c in embeddings.current_active_codes(db_t)}


def start_bulk(code_id: int) -> int:
    """Creates a running bulk run for the code and runs it on a daemon thread. Refused while any
    Jev job runs, unless the code is active and unlocked, and when the code already has a
    current bulk run (an interrupted one is resumed, not restarted)."""
    from .bulk_unlock import unlock_status

    with _lock():
        with TaggingSession() as db_t:
            check_no_jev_job(db_t)
            if db_t.get(Code, code_id) is None:
                raise ScopeCodeNotFound(f"Code {code_id} does not exist.")
            if not _active(db_t, code_id):
                raise RunConflict(f"Code {code_id} is not an active code of the current codebook.")
            if not unlock_status(db_t, code_id)["unlocked"]:
                raise RunConflict(f"Bulk tagging is not unlocked for code {code_id}.")
            current = current_bulk_run(db_t, code_id)
            if current is not None:
                raise RunConflict(
                    f"Code {code_id} already has a current bulk run ({current.status}); resume it instead."
                )
            run_id = create_run(db_t, code_id, bulk=True)
        _launch(run_id, bulk=True)
    return run_id


def cancel_running_bulk(db_t: Session, code_id: int) -> None:
    """Asks the code's newest bulk run to stop if it is running; a name, definition or rules
    change makes its remaining answers stale."""
    run = newest_bulk_runs(db_t).get(code_id)
    if run is None or run.status != "running":
        return
    try:
        cancel(run.id)
    except RunConflict:
        pass


def cancel(run_id: int) -> None:
    """Asks a running bulk run to stop after its current batch."""
    with TaggingSession() as db_t:
        run = db_t.get(SearchRun, run_id)
        if run is None:
            raise RunNotFound(f"Search run {run_id} does not exist.")
        if (run.summary or {}).get("kind") != BULK:
            raise RunConflict(f"Search run {run_id} is not a bulk run; only a bulk run can be cancelled.")
        if run.status != "running":
            raise RunConflict(f"Search run {run_id} is not running.")
    event = _cancel.get(_key(run_id))
    if event is None:
        raise RunConflict(f"Search run {run_id} is not running.")
    event.set()


def resume_bulk(run_id: int) -> None:
    """Restarts a cancelled or failed bulk run, or a done one whose answered count is below its
    total (failed requests, missing answers), on the same row, asking only what it has not
    answered. Refused when the code's name, definition or rules changed after the run started."""
    from .bulk_unlock import last_change_at

    with _lock():
        with TaggingSession() as db_t:
            run = db_t.get(SearchRun, run_id)
            if run is None:
                raise RunNotFound(f"Search run {run_id} does not exist.")
            summary = run.summary or {}
            if summary.get("kind") != BULK:
                raise RunConflict(f"Search run {run_id} is not a bulk run.")
            gaps = run.status == "done" and summary.get("answered", 0) < summary.get("total", 0)
            if run.status not in ("cancelled", "failed") and not gaps:
                raise RunConflict(
                    f"Search run {run_id} is {run.status}; only a cancelled or failed run, or a done run "
                    "with unanswered highlights, resumes."
                )
            check_no_jev_job(db_t)
            code_id = summary["code_id"]
            if not _active(db_t, code_id):
                raise RunConflict(f"Code {code_id} is not an active code of the current codebook.")
            changed = last_change_at(db_t, code_id)
            if changed is not None and _utc_naive(changed) > _utc_naive(run.started_at):
                raise RunConflict(
                    f"Code {code_id} changed after this run started; start a new bulk run once it unlocks again."
                )
            run.status, run.finished_at = "running", None
            run.summary = {k: v for k, v in summary.items() if k != "error"}
            db_t.commit()
        _launch(run_id, bulk=True)


def _background(run_id: int) -> None:
    event = _cancel.get(_key(run_id))
    try:
        _run_in_background(run_id)
    finally:
        _drop_cancel(run_id, event)


def _run_in_background(run_id: int) -> None:
    with CorticoSession() as db_c, TaggingSession() as db_t:
        try:
            client = HttpJevClient()
        except Exception as exc:
            run = db_t.get(SearchRun, run_id)
            run.status, run.finished_at = "failed", _now()
            run.summary = {**(run.summary or {}), "error": f"{type(exc).__name__}: {exc}"}
            db_t.commit()
            return
        try:
            run_search(db_c, db_t, run_id, client, random.Random())
        except Exception:
            log.exception("Search run %s failed", run_id)


def join(run_id: int, timeout: float | None = None) -> None:
    thread = _threads.get(_key(run_id))
    if thread is not None:
        thread.join(timeout)


def fail_orphaned_runs(db_t: Session) -> None:
    """Runs left `running` by a stopped server have no thread; mark them failed."""
    for run in db_t.scalars(select(SearchRun).where(SearchRun.status == "running")):
        thread = _threads.get(_key(run.id))
        if thread is not None and thread.is_alive():
            continue
        run.status, run.finished_at = "failed", _now()
        run.summary = {**(run.summary or {}), "error": "The server stopped during the run."}
    db_t.commit()
