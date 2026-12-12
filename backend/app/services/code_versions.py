from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Code, Codebook, CodebookVersion, CodeRevision, CodeRules, Coding, DriftProposal, HighlightMark
from . import marks
from .bulk_unlock import BOUNDARY_FIELDS
from .codebook_edit import CodeNotFound

# Change events closer than this to the previous one are one version (one accept, restore or
# rollback writes several rows).
GROUP_WINDOW = timedelta(seconds=1)
# A verdict's edge-case mark is written in the same commit as its coding row, a moment apart.
MARK_WINDOW = timedelta(seconds=1)

FIELD_LABELS = {"include": "include rule", "exclude": "exclude rule", "parent_code_id": "parent"}
CHANGE_TYPE_LABELS = {"threshold_only": "Threshold only", "rewrite": "Rewrite"}
# Proposal statuses whose accept wrote rows (a rolled-back proposal was accepted first).
APPLIED_STATUSES = ("accepted", "rolled_back")


@dataclass
class _Version:
    start: datetime
    at: datetime
    revisions: list[CodeRevision] = field(default_factory=list)
    rules: list[tuple[CodeRules, CodeRules | None]] = field(default_factory=list)  # (row, previous row)
    others: list[CodeRevision] = field(default_factory=list)


def _naive_utc(when: datetime) -> datetime:
    """Stored times come back naive (UTC)."""
    return when.astimezone(timezone.utc).replace(tzinfo=None) if when.tzinfo else when


def _text(value) -> str | None:
    return None if value is None else str(value)


def _lines(items) -> str:
    return "\n".join(items or [])


def _code(db: Session, code_id: int) -> Code:
    code = db.get(Code, code_id)
    if code is None:
        raise CodeNotFound(code_id)
    return code


def _build(db: Session, code: Code) -> tuple[_Version, list[_Version], str]:
    """(version 1, later versions oldest first, version 1's summary)."""
    revisions = list(db.scalars(select(CodeRevision).where(CodeRevision.code_id == code.id).order_by(CodeRevision.id)))
    rules_rows = list(db.scalars(select(CodeRules).where(CodeRules.code_id == code.id).order_by(CodeRules.id)))

    created = next((r for r in revisions if r.field == "created"), None)
    if created is not None:
        first_at, first_summary = created.created_at, "Created"
    else:
        first_at, first_summary = db.get(Codebook, code.codebook_id).imported_at, "Imported"
    first = _Version(start=first_at, at=first_at)

    # The change events bulk_unlock.last_change_at counts: name / definition revisions and rules rows.
    events: list[tuple[datetime, int, object]] = [
        (r.created_at, 0, r) for r in revisions if r.field in BOUNDARY_FIELDS
    ]
    previous: CodeRules | None = None
    for row in rules_rows:
        events.append((row.created_at, 1, (row, previous)))
        previous = row
    events.sort(key=lambda e: (e[0], e[1], e[2].id if e[1] == 0 else e[2][0].id))

    later: list[_Version] = []
    for at, kind, item in events:
        if not later or at - later[-1].at > GROUP_WINDOW:
            later.append(_Version(start=at, at=at))
        version = later[-1]
        version.at = max(version.at, at)
        if kind == 0:
            version.revisions.append(item)
        else:
            version.rules.append(item)

    for r in revisions:
        if r.field in BOUNDARY_FIELDS or r.field == "created":
            continue
        _home(first, later, r.created_at).others.append(r)
    return first, later, first_summary


def _home(first: _Version, later: list[_Version], when: datetime) -> _Version:
    """The version a threshold or status revision falls in: the newest one started at or before
    it. Edits and accepts write threshold after name and definition, so an accept's threshold
    joins its version."""
    started = [v for v in later if v.start <= when]
    return started[-1] if started else first


def _changes(version: _Version) -> list[dict]:
    out: list[dict] = []
    for r in sorted([*version.revisions, *version.others], key=lambda r: r.id):
        out.append({"field": r.field, "before": _text(r.before), "after": _text(r.after)})
    for row, prev in version.rules:
        for name in ("include", "exclude"):
            before = getattr(prev, name) if prev is not None else []
            after = getattr(row, name)
            if list(before or []) != list(after or []):
                out.append({
                    "field": name,
                    "before": _lines(before) if prev is not None else None,
                    "after": _lines(after),
                })
    return out


def _fields(changes: list[dict]) -> str:
    names = dict.fromkeys(FIELD_LABELS.get(c["field"], c["field"]) for c in changes)
    return ", ".join(names)


def _summary(version: _Version, changes: list[dict], proposals: list[DriftProposal], restores: list[datetime]) -> str:
    revision_ids = {r.id for r in version.revisions}
    for p in proposals:
        applied = p.applied or {}
        if revision_ids & set(applied.get("revision_ids") or []) or any(
            row.source == "proposal" and row.proposal_id == p.id for row, _ in version.rules
        ):
            change_type = (p.ai_metadata or {}).get("change_type") or ""
            label = CHANGE_TYPE_LABELS.get(change_type, change_type.replace("_", " ").capitalize())
            return f"{label}: {_fields(changes)}" if label else f"Accepted: {_fields(changes)}"
    rolled_back = any(revision_ids & set((p.applied or {}).get("rollback_revision_ids") or []) for p in proposals)
    if rolled_back or any(row.source == "rollback" for row, _ in version.rules):
        return "Rolled back"
    # A restore saves a "before_restore" codebook version just before it writes the code's rows.
    if any(row.source == "restore" for row, _ in version.rules) or any(
        version.start - GROUP_WINDOW <= t <= version.at for t in restores
    ):
        return "Restored"
    return f"Edited: {_fields(changes)}"


def list_versions(db: Session, code_id: int) -> list[dict]:
    """The code's versions, oldest first. Version 1 is its import or creation; each later one is
    a group of change events (name or definition revisions, rules rows) within a second of each
    other, so the newest version's `at` is bulk_unlock's `changed_at`."""
    code = _code(db, code_id)
    first, later, first_summary = _build(db, code)
    proposals = list(
        db.scalars(
            select(DriftProposal)
            .where(DriftProposal.code_id == code_id, DriftProposal.status.in_(APPLIED_STATUSES))
            .order_by(DriftProposal.id)
        )
    )
    restores = list(
        db.scalars(
            select(CodebookVersion.created_at).where(
                CodebookVersion.codebook_id == code.codebook_id, CodebookVersion.source == "before_restore"
            )
        )
    )
    out = [{"version": 1, "at": first.at.isoformat(), "summary": first_summary, "changes": _changes(first)}]
    for number, version in enumerate(later, start=2):
        changes = _changes(version)
        out.append({
            "version": number,
            "at": version.at.isoformat(),
            "summary": _summary(version, changes, proposals, restores),
            "changes": changes,
        })
    return out


def _version_times(db: Session, code: Code) -> list[datetime]:
    first, later, _ = _build(db, code)
    return [first.at, *(v.at for v in later)]


def _count_at(times: list[datetime], when: datetime) -> int:
    when = _naive_utc(when)
    return max(1, sum(1 for t in times if t <= when))


def version_at(db: Session, code_id: int, when: datetime) -> int:
    """The number of versions whose `at` is at or before `when` (at least 1)."""
    return _count_at(_version_times(db, _code(db, code_id)), when)


def history(db: Session, code_id: int, highlight_id: int) -> list[dict]:
    """The researcher's verdicts on the highlight for the code, oldest first, each with the code
    version it was made under and whether it was an edge case."""
    code = _code(db, code_id)
    times = _version_times(db, code)
    rows = list(
        db.scalars(
            select(Coding)
            .where(Coding.code_id == code_id, Coding.highlight_id == highlight_id, Coding.is_ai_generated.is_(False))
            .order_by(Coding.id)
        )
    )
    edge_marks = list(
        db.scalars(
            select(HighlightMark)
            .where(
                HighlightMark.kind == marks.EDGE_CASE,
                HighlightMark.code_id == code_id,
                HighlightMark.highlight_id == highlight_id,
            )
            .order_by(HighlightMark.id)
        )
    )
    out = []
    for i, row in enumerate(rows):
        # The mark a verdict wrote lands a moment after (or before) its row; never reach a later verdict's.
        cutoff = row.created_at + MARK_WINDOW
        if i + 1 < len(rows):
            cutoff = min(cutoff, row.created_at + (rows[i + 1].created_at - row.created_at) / 2)
        current = [m for m in edge_marks if m.created_at <= cutoff]
        out.append({
            "applied": row.status == "applied",
            "edge_case": bool(current and current[-1].active),
            "at": row.created_at.isoformat(),
            "version": _count_at(times, row.created_at),
        })
    return out
