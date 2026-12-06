from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.models import Code, Codebook, CodeRevision, CodeRules, Coding, DriftProposal
from app.models_cortico import Highlight
from app.services import bulk_unlock, judgments, marks


@pytest.fixture(scope="module")
def highlights() -> list[tuple[int, int]]:
    """(highlight_id, conversation_id) for the first 20 snapshot highlights."""
    with CorticoSession() as s:
        return list(s.execute(select(Highlight.id, Highlight.conversation_id).order_by(Highlight.id).limit(20)))


@pytest.fixture
def code() -> int:
    """An active code (threshold 0.5) in a new current codebook."""
    with TaggingSession() as s:
        book = Codebook(name="bulk unlock test")
        s.add(book)
        s.flush()
        c = Code(codebook_id=book.id, name="A", definition="Definition of A.", status="ACTIVE")
        s.add(c)
        s.commit()
        return c.id


@pytest.fixture
def db():
    with TaggingSession() as s:
        yield s
        # Facilitator marks apply to every code, so un-mark them for the tests that follow.
        s.rollback()
        marked = list(marks.facilitator_ids(s))
        if marked:
            judgments.set_facilitator(s, marked, False)


def _ai(db, code_id: int, highlight: tuple[int, int], p: float) -> None:
    db.add(
        Coding(
            code_id=code_id, highlight_id=highlight[0], conversation_id=highlight[1],
            is_ai_generated=True, ai_probability=p, status="suggested", created_by=get_config().user_id,
        )
    )
    db.commit()


# Judgments are stamped "now", so these sit clearly before or after them.
def _earlier() -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=1)


def _later() -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=1)


def _revision(db, code_id: int, field: str, at: datetime) -> None:
    db.add(CodeRevision(code_id=code_id, field=field, before="x", after="y", created_by=101, created_at=at))
    db.commit()


def _proposal(db, code_id: int, status: str, decided_at: datetime) -> None:
    db.add(DriftProposal(code_id=code_id, status=status, base={}, proposed={}, decided_at=decided_at))
    db.commit()


def _verdicts(db, code_id: int, highlights, pairs: list[tuple[bool, bool | None]]) -> None:
    """One (human, AI) pair per highlight, in order; AI None writes no AI row."""
    for (human, ai), h in zip(pairs, highlights):
        if ai is not None:
            _ai(db, code_id, h, 0.9 if ai else 0.1)
        judgments.judge(db, code_id, [h[0]], human)


def test_locked_without_refinement_or_streak(db, code, highlights):
    _verdicts(db, code, highlights, [(True, True)] * 4)
    status = bulk_unlock.unlock_status(db, code)
    assert status["unlocked"] is False
    assert status["path"] is None
    assert status["streak"] == 4
    assert status["streak_needed"] == 5
    assert status["judged_since_refinement"] == 0
    assert status["needed"] == 5


def test_refined_at_is_none_before_any_refinement_and_set_after_one(db, code):
    assert bulk_unlock.unlock_status(db, code)["refined_at"] is None
    at = _earlier()
    _revision(db, code, "definition", at)
    refined_at = bulk_unlock.unlock_status(db, code)["refined_at"]
    assert refined_at == bulk_unlock.last_refinement_at(db, code).isoformat()
    assert datetime.fromisoformat(refined_at).replace(tzinfo=None) == at.replace(tzinfo=None)


def test_refinement_then_five_judgments_unlocks(db, code, highlights):
    _revision(db, code, "definition", _earlier())
    _verdicts(db, code, highlights, [(True, True)] * 3 + [(True, False), (False, True)])
    status = bulk_unlock.unlock_status(db, code)
    assert status["unlocked"] is True
    assert status["path"] == "refinement"
    assert status["judged_since_refinement"] == 5


def test_judgments_before_refinement_do_not_count(db, code, highlights):
    _verdicts(db, code, highlights, [(True, False)] * 5)
    _revision(db, code, "definition", _later())
    status = bulk_unlock.unlock_status(db, code)
    assert status["judged_since_refinement"] == 0
    assert status["unlocked"] is False


@pytest.mark.parametrize("proposal_status", ["accepted", "dismissed", "rolled_back"])
def test_dismissed_and_rolled_back_proposals_are_refinements(db, code, highlights, proposal_status):
    _proposal(db, code, proposal_status, _earlier())
    assert bulk_unlock.last_refinement_at(db, code) is not None
    _verdicts(db, code, highlights, [(True, False)] * 5)
    status = bulk_unlock.unlock_status(db, code)
    assert status["path"] == "refinement"
    assert status["judged_since_refinement"] == 5


def test_no_change_proposal_is_not_a_refinement(db, code, highlights):
    _proposal(db, code, "no_change", _earlier())
    _verdicts(db, code, highlights, [(True, False)] * 5)
    assert bulk_unlock.last_refinement_at(db, code) is None
    status = bulk_unlock.unlock_status(db, code)
    assert status["judged_since_refinement"] == 0
    assert status["unlocked"] is False


def test_threshold_revision_is_not_a_refinement(db, code, highlights):
    _revision(db, code, "threshold", _earlier())
    _verdicts(db, code, highlights, [(True, False)] * 5)
    assert bulk_unlock.last_refinement_at(db, code) is None
    assert bulk_unlock.last_change_at(db, code) is None
    assert bulk_unlock.unlock_status(db, code)["unlocked"] is False


def test_star_counts_as_a_judgment(db, code, highlights):
    _revision(db, code, "name", _earlier())
    _verdicts(db, code, highlights, [(True, True)] * 4)
    judgments.star(db, code, highlights[4][0], True)
    status = bulk_unlock.unlock_status(db, code)
    assert status["judged_since_refinement"] == 5
    assert status["unlocked"] is True


def test_facilitator_turn_does_not_count(db, code, highlights):
    _revision(db, code, "definition", _earlier())
    _verdicts(db, code, highlights, [(True, True)] * 5)
    judgments.set_facilitator(db, [highlights[2][0]], True)
    status = bulk_unlock.unlock_status(db, code)
    assert status["judged_since_refinement"] == 4
    assert status["streak"] == 4
    assert status["agreement"]["n"] == 4
    assert status["unlocked"] is False


def test_clean_streak_of_five_unlocks(db, code, highlights):
    _verdicts(db, code, highlights, [(True, True), (False, False), (True, True), (False, False), (True, True)])
    status = bulk_unlock.unlock_status(db, code)
    assert status["streak"] == 5
    assert status["unlocked"] is True
    assert status["path"] == "clean_streak"


def test_disagreement_restarts_streak(db, code, highlights):
    pairs = [(True, True), (True, True), (True, False), (True, True), (False, False), (True, True)]
    _verdicts(db, code, highlights, pairs)
    status = bulk_unlock.unlock_status(db, code)
    assert status["streak"] == 3
    assert status["unlocked"] is False


def test_streak_skips_highlights_without_an_ai_call(db, code, highlights):
    pairs = [(True, True), (True, True), (True, None), (False, False), (True, None), (True, True), (False, False)]
    _verdicts(db, code, highlights, pairs)
    status = bulk_unlock.unlock_status(db, code)
    assert status["streak"] == 5
    assert status["path"] == "clean_streak"


def test_streak_counts_only_after_last_change(db, code, highlights):
    _verdicts(db, code, highlights, [(True, True)] * 5)
    db.add(CodeRules(code_id=code, include=["x"], exclude=[], source="user", created_at=_later()))
    db.commit()
    assert bulk_unlock.last_change_at(db, code) is not None
    status = bulk_unlock.unlock_status(db, code)
    assert status["streak"] == 0
    assert status["unlocked"] is False


def test_user_rules_edit_is_a_refinement(db, code, highlights):
    db.add(CodeRules(code_id=code, include=["x"], exclude=[], source="user", created_at=_earlier()))
    db.commit()
    assert bulk_unlock.last_refinement_at(db, code) is not None
    _verdicts(db, code, highlights, [(True, False)] * 5)
    status = bulk_unlock.unlock_status(db, code)
    assert status["path"] == "refinement"
    assert status["judged_since_refinement"] == 5


@pytest.mark.parametrize("source", ["proposal", "rollback"])
def test_proposal_rules_row_alone_is_not_a_refinement(db, code, highlights, source):
    db.add(CodeRules(code_id=code, include=["x"], exclude=[], source=source, created_at=_earlier()))
    db.commit()
    _verdicts(db, code, highlights, [(True, False)] * 5)
    assert bulk_unlock.last_change_at(db, code) is not None
    assert bulk_unlock.last_refinement_at(db, code) is None
    status = bulk_unlock.unlock_status(db, code)
    assert status["judged_since_refinement"] == 0
    assert status["unlocked"] is False


def test_highlight_judged_twice_counts_once_at_its_newest_verdict(db, code, highlights):
    _revision(db, code, "definition", _earlier())
    _verdicts(db, code, highlights[1:5], [(True, True)] * 4)
    _ai(db, code, highlights[0], 0.9)
    judgments.judge(db, code, [highlights[0][0]], False)
    judgments.judge(db, code, [highlights[0][0]], True)
    status = bulk_unlock.unlock_status(db, code)
    assert status["judged_since_refinement"] == 5
    assert status["streak"] == 5
    assert status["agreement"]["n"] == 5
    assert status["agreement"]["percent_match"] == pytest.approx(1.0)


def test_agreement_warning_below_config(db, code, highlights):
    _revision(db, code, "definition", _earlier())
    _verdicts(db, code, highlights, [(True, True)] * 3 + [(True, False), (False, True)])
    status = bulk_unlock.unlock_status(db, code)
    assert status["agreement"]["n"] == 5
    assert status["agreement"]["percent_match"] == pytest.approx(0.6)
    assert status["agreement_warning"] is True


def test_no_agreement_warning_at_full_match(db, code, highlights):
    _revision(db, code, "definition", _earlier())
    _verdicts(db, code, highlights, [(True, True)] * 5)
    assert bulk_unlock.unlock_status(db, code)["agreement_warning"] is False


def test_no_agreement_warning_without_judgments(db, code):
    status = bulk_unlock.unlock_status(db, code)
    assert status["agreement"]["n"] == 0
    assert status["agreement_warning"] is False


def test_rules_only_restore_locks_again(db, code, highlights):
    from app.models import SearchRun
    from app.services import versions

    version = versions.save_version(db, "no rules")
    db.add(CodeRules(code_id=code, include=["inc"], exclude=[], source="user", created_at=_earlier()))
    db.commit()
    _verdicts(db, code, highlights, [(True, True)] * 3 + [(True, False), (False, True)])
    assert bulk_unlock.unlock_status(db, code)["path"] == "refinement"
    db.add(SearchRun(scope_code_id=None, status="done", summary={"kind": "bulk", "code_id": code, "total": 0, "answered": 0}))
    db.commit()

    result = versions.restore(db, version.id)
    assert result["changed_codes"] == 1
    status = bulk_unlock.unlock_status(db, code)
    assert status["unlocked"] is False
    assert status["judged_since_refinement"] == 0


def test_streak_breaker_reported(db, code, highlights):
    pairs = [(True, True), (True, True), (False, True), (True, True), (False, False)]
    _verdicts(db, code, highlights, pairs)
    status = bulk_unlock.unlock_status(db, code)
    assert status["streak"] == 2
    assert status["streak_breaker"] == {"highlight_id": highlights[2][0], "human": False, "ai_probability": 0.9}


def test_no_breaker_on_clean_streak(db, code, highlights):
    _verdicts(db, code, highlights, [(True, True), (True, None), (False, False)])
    status = bulk_unlock.unlock_status(db, code)
    assert status["streak"] == 2
    assert status["streak_breaker"] is None


def test_breaker_before_last_change_is_not_reported(db, code, highlights):
    _verdicts(db, code, highlights, [(True, False)])
    _revision(db, code, "definition", _later())
    assert bulk_unlock.unlock_status(db, code)["streak_breaker"] is None


def test_changed_at_is_none_without_a_change(db, code):
    status = bulk_unlock.unlock_status(db, code)
    assert status["changed_at"] is None
    assert status["change_kind"] is None


def test_changed_at_reported(db, code):
    at = _earlier()
    _revision(db, code, "definition", at)
    status = bulk_unlock.unlock_status(db, code)
    assert datetime.fromisoformat(status["changed_at"]).replace(tzinfo=None) == at.replace(tzinfo=None)
    assert status["change_kind"] == "revision"


def test_change_kind_rules_when_rules_row_is_newest(db, code):
    _revision(db, code, "definition", _earlier() - timedelta(minutes=5))
    at = _earlier()
    db.add(CodeRules(code_id=code, include=["x"], exclude=[], source="proposal", created_at=at))
    db.commit()
    status = bulk_unlock.unlock_status(db, code)
    assert status["change_kind"] == "rules"
    assert datetime.fromisoformat(status["changed_at"]).replace(tzinfo=None) == at.replace(tzinfo=None)
