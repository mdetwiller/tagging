from __future__ import annotations

from app.config import get_config
from app.models import Coding, SearchRun
from app.services import judgments
from tests.test_judgments import codes, db  # noqa: F401


def _run(db, summary: dict, scope: int | None = None) -> int:  # noqa: F811
    run = SearchRun(scope_code_id=scope, status="done", requests=0, tokens_used=0, summary=summary)
    db.add(run)
    db.commit()
    return run.id


def _ai(db, code_id: int, hid: int, run_id: int | None) -> int:  # noqa: F811
    row = Coding(code_id=code_id, highlight_id=hid, conversation_id=1, is_ai_generated=True, ai_probability=0.6,
                 status="suggested", created_by=get_config().user_id, run_id=run_id)
    db.add(row)
    db.commit()
    return row.id


def test_call_source_names_what_wrote_jevs_newest_call(db, codes):  # noqa: F811
    a = codes["A"]
    sample = _run(db, {"kind": "sample"})
    rerun = _run(db, {"kind": "sample", "code_id": a, "rescore_of": sample})
    find_more = _run(db, {"kind": "find_more"}, scope=a)
    older = _run(db, {})
    bulk = _run(db, {"kind": "bulk", "code_id": a})
    ids = {
        "sample": _ai(db, a, 910001, sample),
        "rerun": _ai(db, a, 910002, rerun),
        "find_more": _ai(db, a, 910003, find_more),
        "older": _ai(db, a, 910004, older),
        "bulk": _ai(db, a, 910005, bulk),
        "proposal": _ai(db, a, 910006, None),
    }
    labels = judgments._call_sources(db, list(ids.values()) + [0])
    assert {k: labels[v] for k, v in ids.items()} == {
        "sample": "sample", "rerun": "sample", "find_more": "find_more",
        "older": "find_more", "bulk": "bulk", "proposal": "proposal",
    }


def test_newest_call_wins(db, codes):  # noqa: F811
    a = codes["A"]
    sample = _run(db, {"kind": "sample"})
    bulk = _run(db, {"kind": "bulk", "code_id": a})
    _ai(db, a, 910101, sample)
    newest = _ai(db, a, 910101, bulk)
    latest = judgments.latest_by_pair(db, [a], [910101])[(a, 910101)]
    assert latest.ai_id == newest
    assert judgments._call_sources(db, [latest.ai_id]) == {newest: "bulk"}
