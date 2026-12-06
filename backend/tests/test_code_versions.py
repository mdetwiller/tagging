from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import CorticoSession, TaggingSession
from app.main import app
from app.models import Code, Codebook, CodebookVersion, CodeRevision, CodeRules, DriftProposal
from app.models_cortico import Highlight
from app.services import bulk_unlock, code_versions, codebook_edit, judgments, rules
from app.schemas import CodeEdit

client = TestClient(app)


@pytest.fixture(scope="module")
def highlight() -> int:
    with CorticoSession() as s:
        return s.scalar(select(Highlight.id).order_by(Highlight.id).limit(1))


@pytest.fixture
def code() -> int:
    with TaggingSession() as s:
        book = Codebook(name="code versions test")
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


def _at(seconds: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def test_first_version_is_import(db, code):
    versions = code_versions.list_versions(db, code)
    assert len(versions) == 1
    assert versions[0]["version"] == 1
    assert versions[0]["summary"] == "Imported"
    assert versions[0]["changes"] == []


def test_versions_group_accept_rows(db, code):
    accepted_at = _at(10)
    revision = CodeRevision(
        code_id=code, field="definition", before="Definition of A.", after="Wider A.", created_by=101,
        created_at=accepted_at,
    )
    db.add(revision)
    db.flush()
    proposal = DriftProposal(
        code_id=code, status="accepted", base={}, proposed={}, ai_metadata={"change_type": "widen"},
        applied={"revision_ids": [revision.id]}, decided_at=accepted_at + timedelta(milliseconds=30),
    )
    db.add(proposal)
    db.flush()
    db.add(CodeRules(
        code_id=code, include=["Counts stories"], exclude=[], source="proposal", proposal_id=proposal.id,
        created_at=accepted_at + timedelta(milliseconds=20),
    ))
    db.commit()

    versions = code_versions.list_versions(db, code)
    assert [v["version"] for v in versions] == [1, 2]
    v2 = versions[1]
    assert v2["summary"] == "Widen: definition, include rule"
    assert {"field": "definition", "before": "Definition of A.", "after": "Wider A."} in v2["changes"]
    assert {"field": "include", "before": None, "after": "Counts stories"} in v2["changes"]
    assert all(c["field"] != "exclude" for c in v2["changes"])


def test_threshold_edit_not_a_new_version(db, code):
    codebook_edit.edit_code(db, code, CodeEdit(threshold=0.7))
    versions = code_versions.list_versions(db, code)
    assert len(versions) == 1
    assert {"field": "threshold", "before": "0.5", "after": "0.7"} in versions[0]["changes"]

    codebook_edit.edit_code(db, code, CodeEdit(definition="Newer A."))
    versions = code_versions.list_versions(db, code)
    assert len(versions) == 2
    assert versions[1]["summary"] == "Edited: definition"


def test_version_count_matches_unlock_window(db, code):
    codebook_edit.edit_code(db, code, CodeEdit(definition="Second A."))
    rules.set_rules(db, code, ["One"], ["Two"], source="user")
    db.add(CodeRevision(code_id=code, field="name", before="A", after="B", created_by=101, created_at=_at(5)))
    db.commit()
    versions = code_versions.list_versions(db, code)
    assert len(versions) == 3  # the edit and the rules row are one version
    assert versions[-1]["at"] == bulk_unlock.unlock_status(db, code)["changed_at"]
    assert code_versions.version_at(db, code, _at(60)) == 3
    assert code_versions.version_at(db, code, _at(-3600)) == 1


def test_restore_and_rollback_summaries(db, code):
    book_id = db.get(Code, code).codebook_id
    restored_at = _at(10)
    db.add(CodebookVersion(
        codebook_id=book_id, name="Before restoring", snapshot={"codes": {}}, source="before_restore",
        created_by=101, created_at=restored_at,
    ))
    db.add(CodeRevision(
        code_id=code, field="definition", before="x", after="y", created_by=101,
        created_at=restored_at + timedelta(milliseconds=5),
    ))
    db.add(CodeRules(code_id=code, include=[], exclude=["No"], source="rollback", created_at=_at(20)))
    db.commit()
    summaries = [v["summary"] for v in code_versions.list_versions(db, code)]
    assert summaries == ["Imported", "Restored", "Rolled back"]


def test_created_code_summary(code):
    # The fixture's codebook is the current one, so the new code joins it.
    new = client.post("/codes", json={"name": "Fresh code", "definition": "D."}).json()
    versions = client.get(f"/codes/{new['id']}/versions").json()
    assert [v["summary"] for v in versions] == ["Created"]


def test_history_lists_verdicts_with_versions(db, code, highlight):
    judgments.judge(db, code, [highlight], True)
    codebook_edit.edit_code(db, code, CodeEdit(definition="Edited A."))
    judgments.judge(db, code, [highlight], False)
    body = client.get(f"/codes/{code}/highlights/{highlight}/history").json()
    verdicts = body["verdicts"]
    assert [(v["applied"], v["version"]) for v in verdicts] == [(True, 1), (False, 2)]
    assert all(v["edge_case"] is False for v in verdicts)
    assert all(isinstance(v["at"], str) for v in verdicts)


def test_history_edge_flag(db, code, highlight):
    judgments.judge(db, code, [highlight], True, edge_case=True)
    judgments.judge(db, code, [highlight], True)
    verdicts = client.get(f"/codes/{code}/highlights/{highlight}/history").json()["verdicts"]
    assert [v["edge_case"] for v in verdicts] == [True, False]


def test_unknown_code_404():
    assert client.get("/codes/999999/versions").status_code == 404
    assert client.get("/codes/999999/highlights/1/history").status_code == 404
