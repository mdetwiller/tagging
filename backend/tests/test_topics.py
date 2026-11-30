from __future__ import annotations

import json
import re
from collections import Counter
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config import get_config
from app.db import CorticoSession, TaggingSession
from app.models import Code, CodeExemplar
from app.services import topics
from app.services.codebook_import import import_reconciled
from app.services.topics import Group, Item, Turn


@pytest.fixture
def cortico():
    with CorticoSession() as s:
        yield s


@pytest.fixture
def tagging():
    with TaggingSession() as s:
        yield s


def _cfg(**update):
    return get_config().topics.model_copy(update=update)


class FakeClient:
    """Labels each highlight 'subject <id % n_subjects>' (skipping ids in `skip` the first
    time), and groups labels into `n_topics` groups, plus one echo and one invented id."""

    def __init__(self, n_subjects=12, n_topics=12, skip=(), bad_id=True):
        self.n_subjects, self.n_topics, self.skip, self.bad_id = n_subjects, n_topics, set(skip), bad_id
        self.calls: list[str] = []

    def call(self, model, effort, prompt, schema, name):
        self.calls.append(name)
        if name == "topic_labels":
            ids = [int(x) for x in re.findall(r"=== highlight_id (\d+) ===", prompt)]
            items = []
            for hid in ids:
                if hid in self.skip:
                    self.skip.discard(hid)
                    continue
                items.append({"highlight_id": hid, "labels": [f"Subject {hid % self.n_subjects}", "  community PRIDE. "]})
            if self.bad_id:
                items.append({"highlight_id": -1, "labels": ["invented"]})
            return {"items": items}, 100, 10
        rows = re.findall(r"^(L\d+) \| (.+?) \| \d+$", prompt, re.M)
        echo = [mid for mid, text in rows if text.startswith("community pride")]
        rest = [mid for mid, _ in rows if mid not in echo]
        n = self.n_topics if "broad topics" in prompt else max(1, len(rest) // 2)
        groups = [{"name": f"Topic {k}", "definition": f"About {k}.", "member_ids": rest[k::n]} for k in range(n)]
        if self.bad_id and groups:
            groups[0]["member_ids"].append("L99999")
        return {"groups": [g for g in groups if g["member_ids"]], "question_echo_ids": echo}, 500, 50


def test_clip_words():
    assert topics.clip_words("a  b\nc", 5) == "a b c"
    assert topics.clip_words("a b c d", 2) == "a b …"


def test_neighbour_turns_uses_time_with_tolerance():
    turns = [SimpleNamespace(start_offset=s, end_offset=e) for s, e in [(0, 10), (10, 20), (20, 30), (30, 40)]]
    prev, nxt = topics.neighbour_turns(turns, 20.3, 29.8, 0.5)
    assert (prev.start_offset, nxt.start_offset) == (10, 30)
    prev, nxt = topics.neighbour_turns(turns, 0, 40, 0.5)
    assert prev is None and nxt is None


def test_load_items_reads_every_highlight_with_context(cortico, tagging):
    items = topics.load_items(cortico, tagging, _cfg())
    assert len(items) == 4847
    with_prev = [i for i in items if i.previous]
    assert len(with_prev) > 4800
    assert any(i.previous.facilitator for i in with_prev)
    assert all(len(i.previous.text.split()) <= 151 for i in with_prev)
    assert all(len(i.text.split()) <= 601 for i in items)


def test_load_items_leaves_out_facilitator_marked_highlights(cortico, tagging):
    from app.services import marks

    first = topics.load_items(cortico, tagging, _cfg())[0].highlight_id
    marks.write(tagging, marks.FACILITATOR, [first], True)
    tagging.commit()
    try:
        ids = {i.highlight_id for i in topics.load_items(cortico, tagging, _cfg())}
        assert first not in ids
    finally:
        marks.write(tagging, marks.FACILITATOR, [first], False)
        tagging.commit()


def test_read_prompt_hides_project_and_labels_turns():
    item = Item(7, 3, "We lost the clinic.", Turn(True, "What changed?"), None)
    prompt = topics.read_prompt("INSTR", [item])
    assert "PREVIOUS TURN (facilitator): What changed?" in prompt
    assert "HIGHLIGHT: We lost the clinic." in prompt
    assert "NEXT TURN: (none)" in prompt
    assert "project" not in prompt.lower()


def test_read_instructions_list_guide_questions():
    text = topics.read_instructions(["Q2 Proud: Think of a moment..."], 3)
    assert "Q2 Proud: Think of a moment..." in text and "1 to 3" in text


def test_apply_read_output_drops_invented_ids_and_cleans_labels():
    batch = [Item(1, 1, "x", None, None), Item(2, 1, "y", None, None)]
    output = {"items": [
        {"highlight_id": 1, "labels": ["School Funding.", "school funding", "buses", "parks", "roads"]},
        {"highlight_id": 99, "labels": ["invented"]},
        {"highlight_id": 2, "labels": []},
    ]}
    labels, warnings = topics.apply_read_output(output, batch, 3)
    assert labels == {1: ["school funding", "buses", "parks"]}
    assert any("99" in w for w in warnings)


def test_read_pass_retries_skipped_and_reuses_cache(tmp_path):
    cfg = _cfg(batch_size=4, concurrency=2)
    items = [Item(i, 1, f"text {i}", None, None) for i in range(1, 11)]
    client = FakeClient(skip={3})
    cache = topics.ReadCache(tmp_path / "c.jsonl")
    warnings: list[str] = []
    labels = topics.read_pass(items, "I", cfg, client, cache, topics.Usage(), warnings)
    assert set(labels) == set(range(1, 11))
    assert client.calls.count("topic_labels") == 4  # 3 batches, then 1 retry for id 3

    again = FakeClient()
    labels2 = topics.read_pass(items, "I", cfg, again, topics.ReadCache(tmp_path / "c.jsonl"), topics.Usage(), [])
    assert labels2 == labels and again.calls == []


def test_apply_group_output_handles_unknown_duplicate_and_echo_ids():
    members = {"L1": ["a"], "L2": ["b"], "L3": ["pride"], "L4": ["c"]}
    output = {
        "groups": [
            {"name": "One", "definition": "d", "member_ids": ["L1", "L3", "L9"]},
            {"name": "Two", "definition": "d", "member_ids": ["L1", "L2"]},
            {"name": "Empty", "definition": "d", "member_ids": ["L9"]},
        ],
        "question_echo_ids": ["L3"],
    }
    warnings: list[str] = []
    groups, echoes = topics.apply_group_output(output, members, warnings)
    assert [(g.name, g.labels) for g in groups] == [("One", ["a"]), ("Two", ["b"])]
    assert echoes == ["pride"]
    assert any("L9" in w for w in warnings) and any("left out" in w for w in warnings)


def test_merge_pass_stages_when_labels_exceed_chunk():
    counts = Counter({f"label {k}": k + 1 for k in range(30)})
    counts["community pride"] = 5
    client = FakeClient(n_topics=5, bad_id=False)
    groups, echoes = topics.merge_pass(counts, [], _cfg(merge_chunk_labels=10), client, topics.Usage(), [])
    assert client.calls.count("topic_groups") > 1
    assert len(groups) == 5
    assert echoes == ["community pride"]
    covered = {label for g in groups for label in g.labels}
    assert covered == set(counts) - {"community pride"}


def test_build_topics_counts_projects_and_varies_examples():
    items = [Item(1, 10, "a", None, None), Item(2, 10, "b", None, None), Item(3, 20, "c", None, None)]
    groups = [Group("Health", "d", ["clinics", "hospitals"]), Group("Schools", "d", ["schools"])]
    labels = {1: ["clinics", "hospitals"], 2: ["clinics"], 3: ["clinics", "schools"]}
    out = topics.build_topics(groups, labels, items, {10: 1, 20: 2}, {1: "North", 2: "South"}, 3)
    health = out[0]
    assert health["name"] == "Health" and health["highlight_ids"] == [1, 2, 3]
    assert health["project_counts"] == {"North": 2, "South": 1}
    assert health["example_highlight_ids"] == [1, 3]  # one per conversation, best match first
    assert out[1]["highlight_ids"] == [3]


def test_run_writes_importable_topic_codebook(cortico, tagging):
    client = FakeClient(n_topics=12)
    result = topics.run(cortico, tagging, client, ["Q2 Proud: ..."], run_id="t-ok", limit=120)
    assert len(result.topics) == 12
    assert result.labelled == 120
    assert "community pride" in result.echo_labels
    assert len(result.uncovered_conversations) >= 58
    data = json.loads((result.run_dir / "topic_codebook.json").read_text())
    assert data["kind"] == "topics" and len(data["codes"]) == 12
    meta = data["codes"][0]["ai_metadata"]
    assert meta["run_id"] == "t-ok" and meta["read_model"] == get_config().topics.read_model
    assert meta["question_instructions_hash"]

    imported = import_reconciled(tagging, data, "topic_codebook.json")
    assert imported["parents"] == 12 and imported["children"] == 0
    codes = list(tagging.scalars(select(Code).where(Code.codebook_id == imported["codebook_id"])))
    assert {c.source for c in codes} == {"topic_pipeline"}
    assert codes[0].x_source["ai_metadata"]["run_id"] == "t-ok"
    assert codes[0].x_source["topic_report"]["highlight_count"] > 0
    exemplars = list(tagging.scalars(select(CodeExemplar).where(CodeExemplar.code_id.in_([c.id for c in codes]))))
    assert exemplars and {e.source for e in exemplars} == {"topic_pipeline"}
    assert all(e.text.strip() for e in exemplars)


def test_run_stops_when_topic_count_is_out_of_range(cortico, tagging):
    with pytest.raises(topics.TopicCountError):
        topics.run(cortico, tagging, FakeClient(n_topics=4), [], run_id="t-few", limit=40)
    run_dir = get_config().topics.dir_abspath / "t-few"
    assert (run_dir / "merge.json").is_file()
    assert not (run_dir / "topic_codebook.json").exists()


def test_compound_names_flags_joined_subjects():
    names = ["Health", "Arts and gatherings", "Work/commerce", "Faith & ritual", "Rock, paper", "Bandwidth", "Andover schools"]
    flagged = topics.compound_names([Group(n, "", ["x"]) for n in names])
    assert flagged == ["Arts and gatherings", "Work/commerce", "Faith & ritual", "Rock, paper"]


def test_group_prompt_asks_for_single_subject_names():
    prompt = topics._group_prompt([("L1", "clinics", 3)], [], "some topics")
    assert "ONE clean subject category" in prompt
    assert 'no "and", "&", "/"' in prompt


class CompoundClient:
    """Final merge answers with a compound name first; fixes it on retry when `fixes`."""

    def __init__(self, fixes: bool):
        self.fixes, self.prompts = fixes, []

    def call(self, model, effort, prompt, schema, name):
        self.prompts.append(prompt)
        ids = re.findall(r"^(L\d+) \|", prompt, re.M)
        retry = "previous answer joined two subjects" in prompt
        first = "Health" if retry and self.fixes else "Health and care"
        return {"groups": [
            {"name": first, "definition": "d", "member_ids": ids[:1]},
            {"name": "Housing", "definition": "d", "member_ids": ids[1:]},
        ], "question_echo_ids": []}, 10, 1


def test_merge_retries_once_when_names_join_two_subjects():
    client = CompoundClient(fixes=True)
    warnings: list[str] = []
    groups, _ = topics.merge_pass(Counter({"clinics": 3, "rent": 2}), [], _cfg(), client, topics.Usage(), warnings)
    assert [g.name for g in groups] == ["Health", "Housing"]
    assert len(client.prompts) == 2 and '"Health and care"' in client.prompts[1]
    assert not any("join two subjects" in w for w in warnings)


def test_merge_warns_when_retry_still_joins_subjects():
    client = CompoundClient(fixes=False)
    warnings: list[str] = []
    groups, _ = topics.merge_pass(Counter({"clinics": 3, "rent": 2}), [], _cfg(), client, topics.Usage(), warnings)
    assert len(client.prompts) == 2
    assert [g.name for g in groups] == ["Health and care", "Housing"]
    assert any("Health and care" in w for w in warnings)
