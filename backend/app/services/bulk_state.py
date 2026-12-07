from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_config
from ..models import Code, CodeCompletion, Coding, SearchRun
from . import completion, embeddings, marks, search_run
from .bulk_unlock import last_change_at, unlock_status
from .codebook_edit import CodeNotFound
from .completion import COMPLETED, FLAG_DISMISSED
from .judgments import Latest, agreement_current_many, current_samples, latest_by_pair, row_builder


def _code(db_t: Session, code_id: int) -> Code:
    code = db_t.get(Code, code_id)
    if code is None:
        raise CodeNotFound(code_id)
    return code


def _naive(at: datetime | None) -> datetime | None:
    return search_run._utc_naive(at) if at is not None else None


def _current(db_t: Session, newest: SearchRun | None, code_id: int) -> SearchRun | None:
    """The code's newest bulk run if it started at or after the code's last change."""
    return newest if newest is not None and search_run.is_current(newest, last_change_at(db_t, code_id)) else None


def _run_state(run: SearchRun) -> str:
    if run.status in ("running", "done"):
        return run.status
    return "interrupted"


def gaps(run: SearchRun | None) -> int:
    """Highlights the run has not answered: its total less its answered count."""
    summary = (run.summary or {}) if run is not None else {}
    return max(0, summary.get("total", 0) - summary.get("answered", 0))


def _state_name(newest: SearchRun | None, current: SearchRun | None, unlocked: bool) -> str:
    # A run that went stale while running is still running, so it can be cancelled.
    if newest is not None and newest.status == "running":
        return "running"
    if current is not None:
        return _run_state(current)
    if newest is not None:
        return "stale"
    return "ready" if unlocked else "locked"


def _baseline_finish(run: SearchRun) -> datetime:
    """When the run first finished: a gap resume moves finished_at, which must not drop the
    corrections made in between."""
    first = (run.summary or {}).get("first_finished_at")
    return datetime.fromisoformat(first) if first else run.finished_at


def _completion_times(db_t: Session, code_id: int) -> dict[str, datetime]:
    """action -> its newest row's created_at, for the code."""
    rows = db_t.execute(
        select(CodeCompletion.action, func.max(CodeCompletion.created_at))
        .where(CodeCompletion.code_id == code_id)
        .group_by(CodeCompletion.action)
    )
    return {action: at for action, at in rows}


@dataclass
class _Verdict:
    """A highlight's newest human row for a code, and the newest AI probability written
    before it (by id, since rows are append-only)."""

    human_id: int
    applied: bool
    at: datetime
    ai_before: float | None


def _verdicts(db_t: Session, code_ids: Iterable[int]) -> dict[tuple[int, int], _Verdict]:
    """(code_id, highlight_id) -> _Verdict, for every pair with a human row, in one query."""
    ai_now: dict[tuple[int, int], float] = {}
    out: dict[tuple[int, int], _Verdict] = {}
    rows = db_t.execute(
        select(Coding.id, Coding.code_id, Coding.highlight_id, Coding.is_ai_generated, Coding.status,
               Coding.ai_probability, Coding.created_at)
        .where(Coding.code_id.in_(set(code_ids)))
        .order_by(Coding.id)
    )
    for row_id, code_id, hid, is_ai, status, p, at in rows:
        key = (code_id, hid)
        if is_ai:
            ai_now[key] = p
        else:
            out[key] = _Verdict(row_id, status == "applied", _naive(at), ai_now.get(key))
    return out


def _corrections(
    code: Code,
    run: SearchRun | None,
    completion_times: dict[str, datetime],
    verdicts: dict[tuple[int, int], _Verdict],
    facilitator: set[int],
) -> list[int]:
    if run is None or run.status != "done" or run.finished_at is None:
        return []
    baseline = max(
        _naive(t)
        for t in (_baseline_finish(run), completion_times.get(COMPLETED), completion_times.get(FLAG_DISMISSED))
        if t is not None
    )
    out = []
    for (code_id, hid), v in verdicts.items():
        if code_id != code.id or hid in facilitator or v.at <= baseline or v.ai_before is None:
            continue
        if v.applied != (v.ai_before >= code.threshold):
            out.append(hid)
    return sorted(out)


def corrections(db_t: Session, code_id: int, ignore_dismissed: bool = False) -> list[int]:
    """Highlight ids, ascending, whose newest verdict for the code came after the baseline (the
    latest of the current bulk run finishing, the code being marked complete, or the flag being
    dismissed) and overturns the newest AI call written before it, at the current threshold.
    Empty unless the code's current bulk run is done. With ignore_dismissed (drift's view),
    dismissing the flag does not move the baseline."""
    code = _code(db_t, code_id)
    times = _completion_times(db_t, code_id)
    if ignore_dismissed:
        times.pop(FLAG_DISMISSED, None)
    return _corrections(
        code, search_run.current_bulk_run(db_t, code_id), times,
        _verdicts(db_t, [code_id]), marks.facilitator_ids(db_t),
    )


def _corrections_summary(ids: list[int]) -> dict:
    return {"count": len(ids), "highlight_ids": ids, "warn": len(ids) >= get_config().bulk.correction_warn_at}


def _totals(db_t: Session, code: Code, run: SearchRun | None, facilitator: set[int]) -> dict | None:
    """Jev's answers in the run, split at the code's current threshold, leaving out highlights
    marked as facilitator turns since the run."""
    if run is None:
        return None
    newest: dict[int, tuple[int, float]] = {}
    for row_id, hid, p in db_t.execute(
        select(Coding.id, Coding.highlight_id, Coding.ai_probability).where(
            Coding.run_id == run.id, Coding.code_id == code.id, Coding.is_ai_generated.is_(True)
        )
    ):
        if hid in facilitator:
            continue
        if hid not in newest or row_id > newest[hid][0]:
            newest[hid] = (row_id, p)
    above = sum(1 for _, p in newest.values() if p >= code.threshold)
    return {
        "above": above,
        "below": len(newest) - above,
        "unanswered": gaps(run),
    }


REVIEW_BUCKETS = ("human_applied", "human_not_applied", "ai_applied", "ai_not_applied", "unanswered")


def _review_counts(
    corpus_ids: Iterable[int], latest: dict, code: Code, facilitator: set[int], n_corrections: int
) -> dict:
    counts = dict.fromkeys(REVIEW_BUCKETS, 0)
    for hid in corpus_ids:
        if hid in facilitator:
            continue
        row = latest.get((code.id, hid), Latest())
        if row.human is not None:
            counts["human_applied" if row.human == "applied" else "human_not_applied"] += 1
        elif row.ai_probability is not None:
            counts["ai_applied" if row.ai_probability >= code.threshold else "ai_not_applied"] += 1
        else:
            counts["unanswered"] += 1
    return {**counts, "corrections_since_bulk": n_corrections}


def review_counts(db_t: Session, db_c: Session, code_id: int) -> dict:
    """Each non-facilitator highlight in one bucket: a human verdict, else Jev's newest call at
    the current threshold, else unanswered."""
    code = _code(db_t, code_id)
    return _review_counts(
        search_run.corpus(db_c), latest_by_pair(db_t, [code_id]), code, marks.facilitator_ids(db_t),
        len(corrections(db_t, code_id)),
    )


def review_counts_many(
    db_t: Session, db_c: Session, codes: list[Code], latest: dict[tuple[int, int], Latest] | None = None
) -> dict[int, dict]:
    """Code id -> review_counts(), for many codes, loading verdicts, newest bulk runs, facilitator
    turns and the corpus once. `latest` may be passed when the caller already holds
    latest_by_pair() for these codes."""
    ids = [c.id for c in codes]
    latest = latest_by_pair(db_t, ids) if latest is None else latest
    newest = search_run.newest_bulk_runs(db_t)
    verdicts = _verdicts(db_t, ids)
    facilitator = marks.facilitator_ids(db_t)
    corpus_ids = list(search_run.corpus(db_c))
    out: dict[int, dict] = {}
    for code in codes:
        current = _current(db_t, newest.get(code.id), code.id)
        fixed = _corrections(code, current, _completion_times(db_t, code.id), verdicts, facilitator)
        out[code.id] = _review_counts(corpus_ids, latest, code, facilitator, len(fixed))
    return out


def state(db_t: Session, db_c: Session, code_id: int) -> dict:
    """The code's bulk state: locked, ready, running (the newest bulk run is running, even if it
    went stale), done (the current run finished, with or without gaps), interrupted (cancelled
    or failed) or stale (the newest bulk run started before the last name, definition or rules
    change), with review counts and corrections. `run` and `totals` are the current run's,
    or while stale the newest run's, so the old totals can show as out of date; corrections need
    a current run."""
    code = _code(db_t, code_id)
    newest = search_run.newest_bulk_runs(db_t).get(code_id)
    current = _current(db_t, newest, code_id)
    unlock = unlock_status(db_t, code_id)
    facilitator = marks.facilitator_ids(db_t)
    fixed = _corrections(code, current, _completion_times(db_t, code_id), _verdicts(db_t, [code_id]), facilitator)
    return {
        "state": _state_name(newest, current, unlock["unlocked"]),
        "unlock": unlock,
        "run": search_run.serialize_run(newest) if newest is not None else None,
        "totals": _totals(db_t, code, newest, facilitator),
        "review_counts": _review_counts(
            search_run.corpus(db_c), latest_by_pair(db_t, [code_id]), code, facilitator, len(fixed)
        ),
        "corrections": _corrections_summary(fixed),
        "complete": completion.is_complete(db_t, code_id),
    }


UNLOCK_KEYS = ("judged_since_refinement", "needed", "streak", "streak_needed")


def overview(db_t: Session, db_c: Session) -> dict[str, dict]:
    """Code id (as a string) -> {state, unlocked, corrections, warn, complete, totals, unlock,
    agreement, agreement_current, tags, corpus_total, has_sample} for every active code of the current codebook.
    `unlocked` is computed only with no current bulk run (locked, ready or stale) and is false
    otherwise. `totals` are the current run's, as in state(); null without a current run, so a
    stale run's old totals don't show in the list. `unlock` holds unlock_status()'s counts and
    `agreement` its {n, percent_match} (None when n is 0), which drives the agreement warning;
    `agreement_current` is judgments.agreement_current_many's {n, percent_match, kappa, skipped},
    the number the header and code list show. `tags` counts non-facilitator
    highlights whose final is yes (human verdict, else Jev's newest call at the threshold),
    `corpus_total` the non-facilitator corpus, as review_counts() buckets them. Verdicts,
    latest rows, the corpus and completion rows load once; runs and unlock_status are per code."""
    codes = embeddings.current_active_codes(db_t)
    ids = [c.id for c in codes]
    newest = search_run.newest_bulk_runs(db_t)
    verdicts = _verdicts(db_t, ids)
    latest = latest_by_pair(db_t, ids)
    corpus_ids = list(search_run.corpus(db_c))
    facilitator = marks.facilitator_ids(db_t)
    complete = completion.complete_code_ids(db_t)
    samples = current_samples(db_t)
    current_agreement = agreement_current_many(db_t, codes)
    out: dict[str, dict] = {}
    for code in codes:
        run = newest.get(code.id)
        current = _current(db_t, run, code.id)
        unlock = unlock_status(db_t, code.id)
        needs_unlock = current is None and (run is None or run.status != "running")
        unlocked = needs_unlock and unlock["unlocked"]
        fixed = _corrections(code, current, _completion_times(db_t, code.id), verdicts, facilitator)
        summary = _corrections_summary(fixed)
        counts = _review_counts(corpus_ids, latest, code, facilitator, len(fixed))
        out[str(code.id)] = {
            "state": _state_name(run, current, unlocked),
            "unlocked": unlocked,
            "corrections": summary["count"],
            "warn": summary["warn"],
            "complete": code.id in complete,
            "totals": _totals(db_t, code, current, facilitator),
            "unlock": {k: unlock[k] for k in UNLOCK_KEYS},
            "agreement": {"n": unlock["agreement"]["n"], "percent_match": unlock["agreement"]["percent_match"]},
            "agreement_current": current_agreement[code.id],
            "tags": counts["human_applied"] + counts["ai_applied"],
            "corpus_total": sum(counts[k] for k in REVIEW_BUCKETS),
            "has_sample": code.id in samples,
        }
    return out


def bulk_highlights(db_t: Session, db_c: Session, code_id: int, page: int) -> dict:
    """Highlights the current bulk run answered that have no verdict, aren't facilitator turns
    and whose newest AI call is at or above the threshold, in descending probability, one page
    at a time. Rows are shaped like review() rows. It filters on the newest AI call on purpose,
    so every row shows a final yes; a later non-bulk "no" therefore drops a highlight that
    totals.above still counts."""
    code = _code(db_t, code_id)
    page_size = get_config().bulk.page_size
    run = search_run.current_bulk_run(db_t, code_id)
    ids: list[int] = []
    latest = latest_by_pair(db_t, [code_id])
    facilitator_at = marks.facilitator_marked_at(db_t)
    if run is not None:
        answered = set(
            db_t.scalars(
                select(Coding.highlight_id).where(Coding.run_id == run.id, Coding.code_id == code_id).distinct()
            )
        )
        for hid in answered:
            row = latest.get((code_id, hid), Latest())
            if hid in facilitator_at or row.human is not None:
                continue
            if row.ai_probability is not None and row.ai_probability >= code.threshold:
                ids.append(hid)
        ids.sort(key=lambda h: (-latest[(code_id, h)].ai_probability, h))
    shown = ids[page * page_size : (page + 1) * page_size] if page >= 0 else []
    row = row_builder(db_t, db_c, code, latest, shown, {h: "bulk" for h in shown}, facilitator_at)
    return {"total": len(ids), "page": page, "page_size": page_size, "rows": [row(h) for h in shown]}


def spot_check(db_t: Session, db_c: Session, code_id: int, rng: random.Random) -> dict:
    """{bands: [{center, rows}], below_threshold}: for each `bulk.spot_check_bands` center, in configured order
    (high to low by default), up to `bulk.spot_check_per_band` random highlights the current bulk run called within
    [center - halfwidth, center + halfwidth) (the top band also takes 1.0), and up to
    `bulk.spot_check_below_threshold` it called below the threshold, leaving out facilitator turns
    and highlights with a verdict for the code made before the run first finished (any verdict
    while it has not finished). A verdict made after that keeps the highlight in, so judging the
    spot-check never changes the draw. A band wholly below the threshold is left out; one
    straddling it keeps only calls at or above it; one with no candidates has no rows. Candidates
    are sorted before sampling, so the same seed gives the same draw. Rows are shaped like
    review() rows, with their current verdict."""
    code = _code(db_t, code_id)
    cfg = get_config().bulk
    run = search_run.current_bulk_run(db_t, code_id)
    calls: dict[int, tuple[int, float]] = {}
    if run is not None:
        for row_id, hid, p in db_t.execute(
            select(Coding.id, Coding.highlight_id, Coding.ai_probability).where(
                Coding.run_id == run.id, Coding.code_id == code_id, Coding.is_ai_generated.is_(True)
            )
        ):
            if hid not in calls or row_id > calls[hid][0]:
                calls[hid] = (row_id, p)
    latest = latest_by_pair(db_t, [code_id])
    facilitator_at = marks.facilitator_marked_at(db_t)
    finished = _naive(_baseline_finish(run)) if run is not None and run.finished_at is not None else None
    judged_before: set[int] = set()
    for hid, first_at in db_t.execute(
        select(Coding.highlight_id, func.min(Coding.created_at))
        .where(Coding.code_id == code_id, Coding.is_ai_generated.is_(False))
        .group_by(Coding.highlight_id)
    ):
        if finished is None or _naive(first_at) < finished:
            judged_before.add(hid)
    open_calls = {
        hid: p
        for hid, (_, p) in calls.items()
        if p is not None and hid not in facilitator_at and hid not in judged_before
    }
    top = max(cfg.spot_check_bands, default=None)
    bands: list[tuple[float, list[int]]] = []
    for center in cfg.spot_check_bands:
        lo = round(center - cfg.spot_check_band_halfwidth, 6)
        hi = round(center + cfg.spot_check_band_halfwidth, 6)
        if hi <= code.threshold:
            continue
        pool = sorted(
            h for h, p in open_calls.items()
            if max(lo, code.threshold) <= p and (p < hi or (center == top and p == hi))
        )
        bands.append((center, rng.sample(pool, min(cfg.spot_check_per_band, len(pool)))))
    below = sorted(h for h, p in open_calls.items() if p < code.threshold)
    below = rng.sample(below, min(cfg.spot_check_below_threshold, len(below)))
    picked = [h for _, ids in bands for h in ids] + below
    row = row_builder(db_t, db_c, code, latest, picked, {h: "bulk" for h in picked}, facilitator_at)
    return {
        "bands": [{"center": center, "rows": [row(h) for h in ids]} for center, ids in bands],
        "below_threshold": [row(h) for h in below],
    }


def bulk_corrections(db_t: Session, db_c: Session, code_id: int) -> dict:
    """{rows}: the code's corrections (see corrections()) as review rows, newest verdict first."""
    code = _code(db_t, code_id)
    verdicts = _verdicts(db_t, [code_id])
    ids = _corrections(
        code, search_run.current_bulk_run(db_t, code_id), _completion_times(db_t, code_id),
        verdicts, marks.facilitator_ids(db_t),
    )
    ids.sort(key=lambda h: -verdicts[(code_id, h)].human_id)
    latest = latest_by_pair(db_t, [code_id])
    row = row_builder(db_t, db_c, code, latest, ids, {}, marks.facilitator_marked_at(db_t))
    return {"rows": [row(h) for h in ids]}


def all_corrections(db_t: Session, db_c: Session) -> list[dict]:
    """[{code_id, name, rows}] for every active, complete code of the current codebook with at
    least one correction (dismissal respected, the overview's count), ordered by code name; rows
    are bulk_corrections()'s for that code."""
    complete = completion.complete_code_ids(db_t)
    codes = [c for c in embeddings.current_active_codes(db_t) if c.id in complete]
    verdicts = _verdicts(db_t, [c.id for c in codes])
    facilitator = marks.facilitator_ids(db_t)
    out = []
    for code in sorted(codes, key=lambda c: (c.name, c.id)):
        run = search_run.current_bulk_run(db_t, code.id)
        if _corrections(code, run, _completion_times(db_t, code.id), verdicts, facilitator):
            out.append({"code_id": code.id, "name": code.name, **bulk_corrections(db_t, db_c, code.id)})
    return out
