from __future__ import annotations

import pytest
from sqlalchemy import select

from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.models import Codebook, Code, Coding, DriftProposal
from app.models_cortico import Highlight
from app.schemas import CodeEdit
from app.services import bulk_state, drift, judgments, marks
from app.services.codebook_edit import edit_code

RULE = "Names a public official or office"
# Jev's answer to the proposed question per judged highlight; 0-3 are judged yes, 4-7 no.
NEW = [0.75, 0.65, 0.9, 0.8, 0.6, 0.3, 0.72, 0.5]
CUR = [0.6, 0.6, 0.4, 0.8, 0.6, 0.3, 0.2, 0.55]


class FakeJev:
    def __init__(self, hids: list[int]):
        self.index = {h: i for i, h in enumerate(hids)}

    def judge(self, body: dict) -> dict:
        i = self.index[body["state"]["highlight"]["id"]]
        answers = {k: {"type": "noul", "noul": (CUR if k == "cur" else NEW)[i]} for k in body["questions"]}
        return {"answers": answers, "usage": {"input_tokens": 1}}


@pytest.fixture(scope="module")
def highlights() -> list[tuple[int, int]]:
    with CorticoSession() as s:
        return list(s.execute(select(Highlight.id, Highlight.conversation_id).order_by(Highlight.id).limit(12)))


@pytest.fixture
def db():
    with TaggingSession() as s:
        yield s
        s.rollback()
        marked = list(marks.facilitator_ids(s))
        if marked:
            judgments.set_facilitator(s, marked, False)


@pytest.fixture
def setup(db, highlights) -> dict:
    """Code A (threshold 0.5) with highlights 0-3 judged yes and 4-7 no, an old AI call of 0.1
    on each, and a suggested proposal raising the threshold to 0.7 and adding an include rule."""
    book = Codebook(name="agreement current test")
    db.add(book)
    db.flush()
    code = Code(codebook_id=book.id, name="Feeling unheard", definition="People in power do not listen.")
    db.add(code)
    db.commit()
    hids = [h[0] for h in highlights]
    for h in highlights[:8]:
        _ai(db, code.id, h, 0.1)
    judgments.judge(db, code.id, hids[0:4], True)
    judgments.judge(db, code.id, hids[4:8], False)
    proposal = DriftProposal(
        code_id=code.id, status="suggested",
        base={"name": code.name, "definition": code.definition, "threshold": 0.5, "include": [], "exclude": []},
        proposed={"threshold": 0.7, "include": [RULE]},
    )
    db.add(proposal)
    db.commit()
    return {"code": code.id, "proposal": proposal.id, "hids": hids, "highlights": highlights}


def _ai(db, code_id: int, highlight: tuple[int, int], p: float) -> None:
    db.add(
        Coding(
            code_id=code_id, highlight_id=highlight[0], conversation_id=highlight[1],
            is_ai_generated=True, ai_probability=p, status="suggested", created_by=get_config().user_id,
        )
    )
    db.commit()


def _score(db, setup) -> DriftProposal:
    with CorticoSession() as db_c:
        drift.score_proposal(db_c, db, setup["proposal"], FakeJev(setup["hids"][:8]))
    db.expire_all()
    return db.get(DriftProposal, setup["proposal"])


def _current(db, setup) -> dict:
    db.expire_all()
    return judgments.agreement_current(db, setup["code"])


def _stats(pairs: list[tuple[bool, bool]], skipped: int = 0) -> dict:
    s = judgments.agreement_stats(pairs)
    return {"n": s["n"], "percent_match": s["percent_match"], "kappa": s["kappa"], "skipped": skipped}


def _expected_after_accept(humans: list[bool]) -> list[tuple[bool, bool]]:
    return [(h, p >= 0.7) for h, p in zip(humans, NEW)]


HUMANS = [True] * 4 + [False] * 4


def test_without_a_change_every_ai_call_counts(db, setup):
    assert _current(db, setup) == _stats([(h, False) for h in HUMANS])


def test_exact_accept_uses_the_test_answers(db, setup):
    p = _score(db, setup)
    drift.accept(db, setup["proposal"], ["threshold", "rules"])
    got = _current(db, setup)
    after = p.score_summary["after"]
    assert (got["n"], got["percent_match"], got["kappa"], got["skipped"]) == (
        after["n"], after["percent_match"], after["kappa"], 0,
    )


def test_new_verdict_after_accept_updates_the_number(db, setup):
    _score(db, setup)
    drift.accept(db, setup["proposal"], ["threshold", "rules"])
    h8 = setup["highlights"][8]
    _ai(db, setup["code"], h8, 0.95)
    judgments.judge(db, setup["code"], [h8[0]], True)
    assert _current(db, setup) == _stats(_expected_after_accept(HUMANS) + [(True, True)])


def test_changed_verdict_counts_once_at_its_latest_value(db, setup):
    _score(db, setup)
    drift.accept(db, setup["proposal"], ["threshold", "rules"])
    judgments.judge(db, setup["code"], [setup["hids"][6]], True)  # was no; Jev's new call is 0.72
    humans = HUMANS[:6] + [True] + HUMANS[7:]
    assert _current(db, setup) == _stats(_expected_after_accept(humans))


def test_calls_from_an_older_version_are_skipped(db, setup):
    edit_code(db, setup["code"], CodeEdit(definition="People in power ignore what they hear."))
    assert _current(db, setup) == _stats([], skipped=8)
    _ai(db, setup["code"], setup["highlights"][0], 0.9)
    assert _current(db, setup) == _stats([(True, True)], skipped=7)


def test_facilitator_turns_are_left_out(db, setup):
    judgments.set_facilitator(db, [setup["hids"][0]], True)
    assert _current(db, setup) == _stats([(h, False) for h in HUMANS[1:]])


def _accept_without_test_calls(db, setup, monkeypatch, parts=("threshold", "rules"), values=None) -> None:
    with monkeypatch.context() as m:
        m.setattr(drift, "_write_test_calls", lambda *a, **k: 0)
        drift.accept(db, setup["proposal"], list(parts), values)


def test_tested_proposal_without_written_calls_uses_its_new_answers(db, setup, monkeypatch):
    p = _score(db, setup)
    _accept_without_test_calls(db, setup, monkeypatch)
    got = _current(db, setup)
    after = p.score_summary["after"]
    assert (got["n"], got["percent_match"], got["kappa"], got["skipped"]) == (
        after["n"], after["percent_match"], after["kappa"], 0,
    )
    # A call made since the accept wins over the test's answer.
    _ai(db, setup["code"], setup["highlights"][4], 0.95)
    pairs = _expected_after_accept(HUMANS)
    pairs[4] = (False, True)
    assert _current(db, setup) == _stats(pairs)


def test_threshold_edited_accept_uses_the_new_answers_at_the_edited_threshold(db, setup):
    _score(db, setup)
    drift.accept(db, setup["proposal"], ["threshold", "rules"], {"threshold": 0.65})
    assert _current(db, setup) == _stats([(h, p >= 0.65) for h, p in zip(HUMANS, NEW)])


def test_rules_only_accept_uses_the_new_answers(db, setup):
    _score(db, setup)
    drift.accept(db, setup["proposal"], ["rules"])
    assert _current(db, setup) == _stats([(h, p >= 0.5) for h, p in zip(HUMANS, NEW)])


def test_partial_accept_leaving_out_the_proposed_definition_skips(db, setup):
    p = db.get(DriftProposal, setup["proposal"])
    p.proposed = {**p.proposed, "definition": "People in power ignore what they hear."}
    db.commit()
    _score(db, setup)
    drift.accept(db, setup["proposal"], ["threshold", "rules"])
    assert _current(db, setup) == _stats([], skipped=8)


def test_definition_edit_after_the_accept_skips(db, setup):
    _score(db, setup)
    drift.accept(db, setup["proposal"], ["rules"])
    edit_code(db, setup["code"], CodeEdit(definition="People in power ignore what they hear."))
    assert _current(db, setup) == _stats([], skipped=8)


def test_test_answers_skipped_once_the_code_changed_again(db, setup, monkeypatch):
    _score(db, setup)
    _accept_without_test_calls(db, setup, monkeypatch)
    edit_code(db, setup["code"], CodeEdit(definition="People in power ignore what they hear."))
    assert _current(db, setup) == _stats([], skipped=8)


def test_overview_carries_agreement_current(db, setup):
    with CorticoSession() as db_c:
        entry = bulk_state.overview(db, db_c)[str(setup["code"])]
    assert entry["agreement_current"] == _stats([(h, False) for h in HUMANS])
    assert set(entry["agreement"]) == {"n", "percent_match"}
