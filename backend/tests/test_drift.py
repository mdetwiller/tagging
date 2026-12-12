from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.main import app
from app.models import Code, Codebook, Coding, DriftProposal, SearchRun
from app.models_cortico import Highlight
from app.services import bulk_state, completion, drift, judgments, marks, rules


class FakeDriftClient:
    """Offline stand-in for OpenAIDriftClient; records every call."""

    def __init__(self, output: dict | None = None, input_tokens: int = 1200, output_tokens: int = 300, error=None):
        self.output = output if output is not None else _out(
            "narrow", definition="People say officials ignore them.", include=["Names a public official or office"]
        )
        self.input_tokens, self.output_tokens, self.error = input_tokens, output_tokens, error
        self.calls: list[tuple[str, dict]] = []

    def propose(self, prompt: str, schema: dict) -> tuple[dict, int, int]:
        self.calls.append((prompt, schema))
        if self.error is not None:
            raise self.error
        return dict(self.output), self.input_tokens, self.output_tokens


def _out(change_type: str, **fields) -> dict:
    """A model output of the given change type; unset fields are null or empty."""
    out = {
        "change_type": change_type, "name": None, "definition": None, "threshold": None,
        "include": [], "exclude": [], "reason": None,
    }
    out.update(fields)
    return out


@pytest.fixture(scope="module")
def highlights() -> list[tuple[int, int, str]]:
    with CorticoSession() as s:
        return list(
            s.execute(select(Highlight.id, Highlight.conversation_id, Highlight.text).order_by(Highlight.id).limit(10))
        )


@pytest.fixture
def db():
    with TaggingSession() as s:
        yield s


@pytest.fixture
def codes(db) -> dict[str, int]:
    """A codebook with parent P, its children A and B (siblings), and a retired child R."""
    book = Codebook(name="drift test")
    db.add(book)
    db.flush()
    parent = Code(codebook_id=book.id, name="Civic voice", definition="Talk about being heard.")
    db.add(parent)
    db.flush()
    ids = {"P": parent.id}
    for name, definition, status in (
        ("Feeling unheard", "People in power do not listen.", "ACTIVE"),
        ("Being consulted", "People are asked for their views.", "ACTIVE"),
        ("Old code", "Retired.", "RETIRED"),
    ):
        code = Code(codebook_id=book.id, parent_code_id=parent.id, name=name, definition=definition, status=status)
        db.add(code)
        db.flush()
        ids[name] = code.id
    db.commit()
    return {"P": ids["P"], "A": ids["Feeling unheard"], "B": ids["Being consulted"], "R": ids["Old code"]}


def _ai(db, code_id: int, h, p: float) -> None:
    db.add(
        Coding(
            code_id=code_id, highlight_id=h[0], conversation_id=h[1], is_ai_generated=True,
            ai_probability=p, status="suggested", created_by=get_config().user_id,
        )
    )
    db.commit()


def _disagree(db, code_id: int, highlights) -> None:
    """Highlight 0: AI yes, human no (a disagreement). Highlight 1: both yes (an agreement)."""
    _ai(db, code_id, highlights[0], 0.9)
    judgments.judge(db, code_id, [highlights[0][0]], False)
    _ai(db, code_id, highlights[1], 0.8)
    judgments.judge(db, code_id, [highlights[1][0]], True)


def _count(db, code_id: int) -> int:
    return db.scalar(select(func.count()).select_from(DriftProposal).where(DriftProposal.code_id == code_id))


def test_no_disagreement_makes_no_call_and_no_row(db, codes, highlights):
    a = codes["A"]
    _ai(db, a, highlights[1], 0.8)
    judgments.judge(db, a, [highlights[1][0]], True)
    fake = FakeDriftClient()
    assert drift.draft(db, a, 5, fake) is None
    assert fake.calls == []
    assert _count(db, a) == 0


def test_disagreement_drafts_one_suggested_proposal(db, codes, highlights):
    a = codes["A"]
    rules.set_rules(db, a, ["Mentions government"], [], "user")
    _disagree(db, a, highlights)
    fake = FakeDriftClient()
    p = drift.draft(db, a, 7, fake)

    assert len(fake.calls) == 1
    prompt, schema = fake.calls[0]
    assert p.status == "suggested"
    assert p.base == {
        "name": "Feeling unheard", "definition": "People in power do not listen.", "threshold": 0.5,
        "include": ["Mentions government"], "exclude": [],
    }
    assert p.proposed == {
        "definition": "People say officials ignore them.", "include": ["Names a public official or office"],
    }
    assert p.rationale == ""
    assert p.disagreements == [highlights[0][0]]
    assert p.session_judgments == 7
    assert p.tokens == 1500
    meta = p.ai_metadata
    assert meta["model"] == get_config().drift.model
    assert meta["reasoning_effort"] == get_config().drift.reasoning_effort
    assert (meta["input_tokens"], meta["output_tokens"]) == (1200, 300)
    assert meta["prompt"] == prompt
    assert meta["change_type"] == "narrow"
    assert meta["judged_count"] == 2

    # The prompt carries the code, its rules, the codebook's other active codes and judged
    # highlights, disagreements first.
    assert "Feeling unheard" in prompt and "People in power do not listen." in prompt
    assert "Mentions government" in prompt
    assert "Civic voice" in prompt
    assert "Being consulted" in prompt and "People are asked for their views." in prompt
    assert "Old code" not in prompt
    assert highlights[0][2] in prompt and highlights[1][2] in prompt
    assert prompt.index(highlights[0][2]) < prompt.index(highlights[1][2])
    assert "belong to several topics" in prompt
    assert "40 to 60 words" in prompt
    assert "never names another" in prompt
    assert "at most 2 include" in prompt
    # One disagreement is too few for a threshold change, so the option is not offered.
    assert "threshold_only" not in prompt

    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"change_type", "name", "definition", "threshold", "include", "exclude", "reason"}
    assert "rationale" not in schema["properties"]


def test_second_draft_returns_suggested_without_call(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    first = drift.draft(db, a, 5, FakeDriftClient())
    fake = FakeDriftClient()
    second = drift.draft(db, a, 9, fake)
    assert second.id == first.id
    assert second.session_judgments == 5
    assert fake.calls == []
    assert _count(db, a) == 1


def test_invalid_values_are_dropped(db, codes, highlights):
    a = codes["A"]
    rules.set_rules(db, a, ["Keep me"], [], "user")
    _disagree(db, a, highlights)
    fake = FakeDriftClient(
        _out(
            "reframe", name="  being CONSULTED ", definition="  People in power do not listen. ",
            include=["  Keep me ", "", "   "], exclude=["", "  "],
        )
    )
    p = drift.draft(db, a, 5, fake)
    assert p.status == "no_change"
    assert p.proposed == {}
    assert p.tokens == 1500


def test_validation_keeps_valid_fields_and_caps_rules_at_two(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    fake = FakeDriftClient(
        _out(
            "reframe", name="  Feeling ignored ", include=[f"rule {i}" for i in range(10)],
            exclude=[" Only about family "],
        )
    )
    p = drift.draft(db, a, 5, fake)
    assert p.status == "suggested"
    assert p.proposed == {"name": "Feeling ignored", "include": ["rule 0", "rule 1"], "exclude": ["Only about family"]}
    assert len(fake.calls) == 1  # no second (merge) call


@pytest.mark.parametrize("empty", [[], ["", " "]])
def test_empty_rules_list_means_no_change(db, codes, highlights, empty):
    a = codes["A"]
    rules.set_rules(db, a, ["Keep me"], [], "user")
    _disagree(db, a, highlights)
    fake = FakeDriftClient(_out("narrow", include=empty))
    p = drift.draft(db, a, 5, fake)
    assert p.status == "no_change"
    assert p.proposed == {}
    assert "empty list leaves" in fake.calls[0][0]


@pytest.mark.parametrize(
    "change_type, kept",
    [
        ("narrow", {"definition", "include"}),
        ("widen", {"definition", "include"}),
        ("reframe", {"name", "definition", "include"}),
    ],
)
def test_change_type_limits_the_fields(db, codes, highlights, change_type, kept):
    a = codes["A"]
    _disagree(db, a, highlights)
    fake = FakeDriftClient(
        _out(change_type, name="Feeling ignored", definition="New text.", threshold=0.7, include=["A kind"])
    )
    p = drift.draft(db, a, 5, fake)
    assert set(p.proposed) == kept
    assert p.ai_metadata["change_type"] == change_type


def _disagree_three(db, code_id: int, highlights) -> None:
    """Highlights 2-4: AI yes, human no (three disagreements)."""
    for h in highlights[2:5]:
        _ai(db, code_id, h, 0.9)
        judgments.judge(db, code_id, [h[0]], False)


def test_threshold_only_needs_enough_disagreements(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    out = _out("threshold_only", definition="Ignored.", threshold=0.7)
    p = drift.draft(db, a, 5, FakeDriftClient(out))
    # One disagreement: the threshold is dropped, and nothing else is allowed for this type.
    assert p.status == "no_change" and p.proposed == {}

    b = codes["B"]
    _disagree_three(db, b, highlights)
    fake = FakeDriftClient(out)
    p = drift.draft(db, b, 5, fake)
    assert p.status == "suggested"
    assert p.proposed == {"threshold": 0.7}
    assert "threshold_only" in fake.calls[0][0]


def test_unknown_change_type_saves_no_change(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    p = drift.draft(db, a, 5, FakeDriftClient(_out("rewrite", definition="New text.")))
    assert p.status == "no_change"
    assert p.proposed == {}


def test_no_change_keeps_its_reason_and_waits_for_new_verdicts(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    first = drift.draft(db, a, 5, FakeDriftClient(_out("no_change", reason="  Borderline calls.  ")))
    assert first.status == "no_change"
    assert first.rationale == "Borderline calls."
    assert first.ai_metadata["change_type"] == "no_change"
    assert first.ai_metadata["judged_count"] == 2

    # Four more verdicts: still the same answer, without a call.
    for h in highlights[2:6]:
        judgments.judge(db, a, [h[0]], True)
    fake = FakeDriftClient()
    assert drift.draft(db, a, 5, fake).id == first.id
    assert fake.calls == []

    # The fifth new verdict allows a new draft.
    judgments.judge(db, a, [highlights[6][0]], True)
    again = drift.draft(db, a, 5, fake)
    assert again.id != first.id
    assert again.status == "suggested"
    assert len(fake.calls) == 1


def test_no_change_without_a_count_does_not_block(db, codes, highlights):
    """Rows drafted before the count was stored never hold back a new draft."""
    a = codes["A"]
    _disagree(db, a, highlights)
    db.add(DriftProposal(code_id=a, status="no_change", base={}, proposed={}, tokens=0, ai_metadata={}))
    db.commit()
    fake = FakeDriftClient()
    assert drift.draft(db, a, 5, fake).status == "suggested"
    assert len(fake.calls) == 1


def test_prompt_shows_topic_labels(db, codes, highlights):
    a = codes["A"]
    code = db.get(Code, a)
    code.x_source = {"topic_report": {"labels": [f"label {i}" for i in range(30)]}}
    db.commit()
    _disagree(db, a, highlights)
    prompt = drift.build_prompt(db, code)
    assert "label 0, label 1" in prompt
    assert "label 19" in prompt and "label 20" not in prompt


def test_unparseable_response_records_its_tokens(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    now = datetime(2031, 5, 20, 15, 0).astimezone()
    error = drift.DriftCallError("bad JSON", input_tokens=900, output_tokens=40)
    with pytest.raises(drift.DraftFailed) as info:
        drift.draft(db, a, 5, FakeDriftClient(error=error), now=now)
    p = info.value.proposal
    assert p.status == "failed"
    assert p.tokens == 940
    assert (p.ai_metadata["input_tokens"], p.ai_metadata["output_tokens"]) == (900, 40)
    assert drift.today_tokens(db, now) == 940


def test_client_failure_saves_failed_row(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    with pytest.raises(drift.DraftFailed) as info:
        drift.draft(db, a, 5, FakeDriftClient(error=RuntimeError("boom")))
    p = info.value.proposal
    assert p.status == "failed"
    assert p.tokens == 0
    assert "boom" in p.ai_metadata["error"]
    # A failed proposal doesn't block the next draft.
    fake = FakeDriftClient()
    assert drift.draft(db, a, 5, fake).status == "suggested"
    assert len(fake.calls) == 1


def test_not_found_and_retired(db, codes):
    with pytest.raises(drift.CodeNotFound):
        drift.draft(db, 10**9, 1, FakeDriftClient())
    with pytest.raises(drift.CodeRetired):
        drift.draft(db, codes["R"], 1, FakeDriftClient())


def _spent(db, code_id: int, tokens: int, at: datetime) -> None:
    db.add(
        DriftProposal(
            code_id=code_id, status="dismissed", base={}, proposed={}, tokens=tokens,
            created_at=at.astimezone(timezone.utc),
        )
    )
    db.commit()


def test_cap_boundary_and_yesterday_not_counted(db, codes, highlights, monkeypatch):
    a = codes["A"]
    _disagree(db, a, highlights)
    # A local noon on a day no other test writes to.
    now = datetime(2031, 3, 12, 12, 0).astimezone()
    _spent(db, codes["B"], 400_000, now - timedelta(days=1))
    _spent(db, codes["B"], 495_000, now.replace(hour=0, minute=1))
    estimate = drift.estimate_tokens(drift.build_prompt(db, db.get(Code, a)))
    assert drift.today_tokens(db, now) == 495_000

    monkeypatch.setattr(get_config().drift, "daily_token_cap", 495_000 + estimate - 1)
    fake = FakeDriftClient()
    with pytest.raises(drift.TokenCapReached):
        drift.draft(db, a, 5, fake, now=now)
    assert fake.calls == []
    assert _count(db, a) == 0

    monkeypatch.setattr(get_config().drift, "daily_token_cap", 495_000 + estimate)
    p = drift.draft(db, a, 5, fake, now=now)
    assert len(fake.calls) == 1
    assert p.status == "suggested"
    assert drift.today_tokens(db, now) == 495_000 + 1500
    assert drift.today_tokens(db, now + timedelta(days=1)) == 0


def test_review_focus_cap_example(db, codes, highlights, monkeypatch):
    """495,000 tokens today plus an estimate of 6,000 is refused (cap 500,000)."""
    a = codes["A"]
    _disagree(db, a, highlights)
    now = datetime(2031, 4, 2, 9, 30).astimezone()
    _spent(db, codes["B"], 495_000, now)
    monkeypatch.setattr(drift, "estimate_tokens", lambda prompt: 6_000)
    fake = FakeDriftClient()
    with pytest.raises(drift.TokenCapReached):
        drift.draft(db, a, 5, fake, now=now)
    assert fake.calls == []


# Routes


@pytest.fixture
def client(monkeypatch):
    fake = FakeDriftClient()
    monkeypatch.setattr(drift, "OpenAIDriftClient", lambda: fake)
    with TestClient(app) as c:
        c.fake = fake
        yield c


def test_route_no_disagreement(client, codes):
    r = client.post(f"/codes/{codes['A']}/drift", json={"session_judgments": 3})
    assert r.status_code == 200
    assert r.json() == {"status": "no_disagreement"}
    assert client.fake.calls == []


def test_route_drafts_and_lists(client, db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    r = client.post(f"/codes/{a}/drift", json={"session_judgments": 3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "suggested"
    assert body["code_id"] == a
    assert body["tokens"] == 1500
    assert set(body) >= {
        "id", "base", "proposed", "applied", "rationale", "disagreements", "session_judgments",
        "ai_metadata", "score_status", "score_summary", "created_at", "decided_at",
    }
    again = client.post(f"/codes/{a}/drift", json={"session_judgments": 4}).json()
    assert again["id"] == body["id"]
    assert len(client.fake.calls) == 1

    listed = client.get(f"/codes/{a}/proposals").json()
    assert [p["id"] for p in listed] == [body["id"]]
    assert listed[0]["score_summary"] is None

    spend = client.get("/drift/spend").json()
    assert spend["cap_tokens"] == get_config().drift.daily_token_cap
    assert spend["today_tokens"] >= 1500


def test_route_errors(client, db, codes, highlights, monkeypatch):
    assert client.post("/codes/999999999/drift", json={"session_judgments": 1}).status_code == 404
    assert client.get("/codes/999999999/proposals").status_code == 404
    assert client.post(f"/codes/{codes['R']}/drift", json={"session_judgments": 1}).status_code == 409

    a = codes["A"]
    _disagree(db, a, highlights)
    monkeypatch.setattr(drift, "estimate_tokens", lambda prompt: 10**9)
    r = client.post(f"/codes/{a}/drift", json={"session_judgments": 1})
    assert r.status_code == 409
    assert r.json()["detail"] == "Daily drift token limit reached"

    monkeypatch.setattr(drift, "estimate_tokens", lambda prompt: 1)
    client.fake.error = RuntimeError("upstream down")
    r = client.post(f"/codes/{a}/drift", json={"session_judgments": 1})
    assert r.status_code == 502
    assert client.get(f"/codes/{a}/proposals").json()[0]["status"] == "failed"


def test_openai_client_uses_configured_timeout(monkeypatch):
    config = get_config()
    assert config.drift.timeout_seconds == 120
    monkeypatch.setattr(config.drift, "timeout_seconds", 42.0)
    assert drift.client_options()["timeout"] == 42.0


CORRECTIONS_HEADING = "Corrections since the bulk run (weigh these most):"
EDGE_TAG = "[edge case: belongs, but borderline]"


def _tagged_with_correction(db, code_id: int, highlights) -> None:
    """Sample disagreements on highlights 0 and 1 (judged before a done bulk run finished) and
    one correction on highlight 5, judged after it, which sorts last by id."""
    now = datetime.now(timezone.utc)
    for h in highlights[:2]:
        _ai(db, code_id, h, 0.9)
        db.add(Coding(
            code_id=code_id, highlight_id=h[0], conversation_id=h[1], is_ai_generated=False,
            status="not_applied", created_by=get_config().user_id, created_at=now - timedelta(minutes=100),
        ))
    run = SearchRun(
        scope_code_id=None, status="done", started_at=now - timedelta(minutes=90),
        finished_at=now - timedelta(minutes=60),
        summary={"kind": "bulk", "code_id": code_id, "total": 1, "answered": 1},
    )
    db.add(run)
    db.flush()
    h = highlights[5]
    db.add(Coding(
        code_id=code_id, highlight_id=h[0], conversation_id=h[1], is_ai_generated=True, ai_probability=0.9,
        status="suggested", created_by=get_config().user_id, run_id=run.id, created_at=now - timedelta(minutes=80),
    ))
    db.add(Coding(
        code_id=code_id, highlight_id=h[0], conversation_id=h[1], is_ai_generated=False,
        status="not_applied", created_by=get_config().user_id, created_at=now - timedelta(minutes=10),
    ))
    db.commit()


def _assert_correction_first(prompt: str, highlights) -> None:
    correction = prompt.index(highlights[5][2])
    assert prompt.index(CORRECTIONS_HEADING) < correction
    assert correction < prompt.index(highlights[0][2])
    assert correction < prompt.index(highlights[1][2])


def test_prompt_lists_corrections_first(db, codes, highlights):
    a = codes["A"]
    _tagged_with_correction(db, a, highlights)
    assert judgments.disagreements(db, a) == sorted(h[0] for h in (highlights[0], highlights[1], highlights[5]))
    _assert_correction_first(drift.build_prompt(db, db.get(Code, a)), highlights)


def test_dismissed_corrections_still_first(db, codes, highlights):
    a = codes["A"]
    _tagged_with_correction(db, a, highlights)
    completion.dismiss_flag(db, a)
    db.expire_all()
    assert bulk_state.corrections(db, a) == []
    _assert_correction_first(drift.build_prompt(db, db.get(Code, a)), highlights)


def test_prompt_without_corrections_has_no_heading(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    assert CORRECTIONS_HEADING not in drift.build_prompt(db, db.get(Code, a))


def test_prompt_marks_edge_cases(db, codes, highlights):
    a = codes["A"]
    _ai(db, a, highlights[0], 0.2)
    judgments.judge(db, a, [highlights[0][0]], True, edge_case=True)  # disagrees with Jev
    _ai(db, a, highlights[1], 0.8)
    judgments.judge(db, a, [highlights[1][0]], True, edge_case=True)  # agrees with Jev
    prompt = drift.build_prompt(db, db.get(Code, a))
    lines = prompt.splitlines()
    text_line = lines.index(f"   Text: {highlights[0][2]}")
    assert lines[text_line - 1].endswith(EDGE_TAG)
    assert "[DISAGREEMENT]" in lines[text_line - 1]
    assert prompt.split("## Judged highlights")[1].count(EDGE_TAG) == 1
    assert highlights[1][2] not in prompt  # an edge case Jev agrees with feeds nothing


def test_agreeing_edge_case_alone_drafts_nothing(db, codes, highlights):
    a = codes["A"]
    _ai(db, a, highlights[1], 0.8)
    judgments.judge(db, a, [highlights[1][0]], True, edge_case=True)
    fake = FakeDriftClient()
    assert drift.draft(db, a, 5, fake) is None
    assert fake.calls == []


STAR_TAG = "[starred by the researcher: a clear example]"


def test_prompt_sends_starred_highlights_tagged(db, codes, highlights, monkeypatch):
    a = codes["A"]
    _ai(db, a, highlights[0], 0.1)
    judgments.judge(db, a, [highlights[0][0]], False)  # agrees with Jev, oldest verdict
    _ai(db, a, highlights[1], 0.9)
    judgments.judge(db, a, [highlights[1][0]], True)  # the star, judged early
    for h in highlights[2:5]:
        _ai(db, a, h, 0.9)
        judgments.judge(db, a, [h[0]], True)  # newer agreeing verdicts
    _ai(db, a, highlights[5], 0.9)
    judgments.judge(db, a, [highlights[5][0]], False)  # the disagreement
    marks.write(db, marks.STAR, [highlights[1][0]], True, code_id=a)
    db.commit()
    monkeypatch.setattr(get_config().drift, "max_judged_examples", 2)
    prompt = drift.build_prompt(db, db.get(Code, a))
    lines = prompt.splitlines()
    star_line = lines[lines.index(f"   Text: {highlights[1][2]}") - 1]
    assert star_line.endswith(STAR_TAG) and "[DISAGREEMENT]" not in star_line
    assert prompt.index(highlights[5][2]) < prompt.index(highlights[1][2])  # disagreements stay first
    assert highlights[4][2] not in prompt  # the star takes the slot ahead of newer verdicts
    assert prompt.split("## Judged highlights")[1].count(STAR_TAG) == 1


def test_unstarred_highlight_loses_its_tag(db, codes, highlights):
    a = codes["A"]
    _ai(db, a, highlights[0], 0.9)
    judgments.judge(db, a, [highlights[0][0]], True)
    marks.write(db, marks.STAR, [highlights[0][0]], True, code_id=a)
    db.commit()
    marks.write(db, marks.STAR, [highlights[0][0]], False, code_id=a)
    db.commit()
    assert STAR_TAG not in drift.build_prompt(db, db.get(Code, a)).split("## Judged highlights")[1]


def _rewrite_out(**fields) -> dict:
    out = {"name": "Being heard by officials", "definition": "Use for talk about officials listening.", "include": [], "exclude": []}
    out.update(fields)
    return out


def _judge_yeses(db, code_id: int, highlights, n: int) -> None:
    """Highlights 0..n-1 judged yes, each agreeing with Jev (so there is no disagreement)."""
    for h in highlights[:n]:
        _ai(db, code_id, h, 0.9)
        judgments.judge(db, code_id, [h[0]], True)


def test_rewrite_needs_enough_yeses(db, codes, highlights):
    a = codes["A"]
    _judge_yeses(db, a, highlights, 4)
    fake = FakeDriftClient(output=_rewrite_out())
    with pytest.raises(drift.TooFewExamples, match="at least 5"):
        drift.draft_rewrite(db, a, 0, fake)
    assert fake.calls == [] and _count(db, a) == 0


def test_rewrite_writes_fresh_from_verdicts(db, codes, highlights):
    a = codes["A"]
    rules.set_rules(db, a, ["An old include rule"], [], source="user")
    _judge_yeses(db, a, highlights, 6)
    _ai(db, a, highlights[6], 0.2)
    judgments.judge(db, a, [highlights[6][0]], False)
    marks.write(db, marks.STAR, [highlights[2][0]], True, code_id=a)
    marks.write(db, marks.FACILITATOR, [highlights[5][0]], True)
    db.commit()
    try:
        assert judgments.disagreements(db, a) == []  # a rewrite needs no disagreement
        fake = FakeDriftClient(output=_rewrite_out())
        proposal = drift.draft_rewrite(db, a, 2, fake)
    finally:
        marks.write(db, marks.FACILITATOR, [highlights[5][0]], False)
        db.commit()

    prompt, schema = fake.calls[0]
    assert schema is drift.REWRITE_SCHEMA
    code = db.get(Code, a)
    for anchor in (code.name, code.definition, "An old include rule"):
        assert anchor not in prompt
    belong, not_belong = prompt.split("## Highlights that belong")[1].split("## Highlights that do not belong")
    assert belong.index(highlights[2][2]) < belong.index(highlights[0][2])  # the star leads
    assert STAR_TAG in belong.splitlines()[1]
    assert highlights[5][2] not in prompt  # facilitator turns are left out
    assert highlights[6][2] in not_belong
    assert "Being consulted" in prompt  # the other topics stay, so the name doesn't collide

    assert proposal.status == "suggested"
    assert proposal.ai_metadata["change_type"] == "rewrite" and proposal.ai_metadata["mode"] == "rewrite"
    assert proposal.ai_metadata["example_count"] == 6
    assert proposal.proposed == {
        "name": "Being heard by officials", "definition": "Use for talk about officials listening.", "include": [],
    }
    accepted = drift.accept(db, proposal.id, ["rules"])
    assert accepted.status == "accepted"
    assert rules.current_rules(db, a) == ([], [])  # a rewrite's empty rules clear the old ones


def test_rewrite_refused_while_a_proposal_is_open(db, codes, highlights):
    a = codes["A"]
    _judge_yeses(db, a, highlights, 5)
    drift.draft_rewrite(db, a, 0, FakeDriftClient(output=_rewrite_out()))
    fake = FakeDriftClient(output=_rewrite_out())
    with pytest.raises(drift.ProposalOpen):
        drift.draft_rewrite(db, a, 0, fake)
    assert fake.calls == []


def test_rewrite_no_change_does_not_hold_back_a_drift_check(db, codes, highlights):
    a = codes["A"]
    _judge_yeses(db, a, highlights, 5)
    code = db.get(Code, a)
    same = drift.draft_rewrite(db, a, 0, FakeDriftClient(output=_rewrite_out(name=code.name, definition=code.definition)))
    assert same.status == "no_change"
    _ai(db, a, highlights[6], 0.9)
    judgments.judge(db, a, [highlights[6][0]], False)
    fake = FakeDriftClient()
    assert drift.draft(db, a, 1, fake).status == "suggested"
    assert len(fake.calls) == 1


def test_ordinary_draft_cannot_answer_rewrite(db, codes, highlights):
    a = codes["A"]
    _disagree(db, a, highlights)
    proposal = drift.draft(db, a, 1, FakeDriftClient(output=_out("rewrite", name="Other", definition="Changed.")))
    assert proposal.status == "no_change" and proposal.proposed == {}


def test_route_rewrite(client, db, codes, highlights):
    a = codes["A"]
    r = client.post(f"/codes/{a}/drift", json={"session_judgments": 0, "rewrite": True})
    assert r.status_code == 409 and "at least 5" in r.json()["detail"]
    _judge_yeses(db, a, highlights, 5)
    client.fake.output = _rewrite_out()
    r = client.post(f"/codes/{a}/drift", json={"session_judgments": 0, "rewrite": True})
    assert r.status_code == 200, r.text
    assert r.json()["change_type"] == "rewrite"
    r = client.post(f"/codes/{a}/drift", json={"session_judgments": 0, "rewrite": True})
    assert r.status_code == 409 and "open proposal" in r.json()["detail"]
