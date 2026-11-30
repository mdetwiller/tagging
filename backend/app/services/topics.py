from __future__ import annotations

import bisect
import hashlib
import json
import logging
import re
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import TopicsConfig, get_config
from ..models_cortico import Conversation, GuideQuestion, Highlight, Project, Snippet
from . import marks

log = logging.getLogger(__name__)

PROMPT_VERSION = "topics-v1"

READ_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "highlight_id": {"type": "integer"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["highlight_id", "labels"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}

GROUP_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "definition": {"type": "string"},
                    "member_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "definition", "member_ids"],
                "additionalProperties": False,
            },
        },
        "question_echo_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["groups", "question_echo_ids"],
    "additionalProperties": False,
}


class TopicCountError(RuntimeError):
    """The merge produced fewer or more topics than config.topics allows."""


class TopicsClient(Protocol):
    def call(self, model: str, effort: str | None, prompt: str, schema: dict, name: str) -> tuple[dict, int, int]:
        """The parsed JSON output, input tokens and output tokens."""
        ...


class OpenAITopicsClient:
    """Paid. Never construct this in tests."""

    def __init__(self) -> None:
        config = get_config()
        api_key = config.openai_api_key()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set in the environment or backend/.env.")
        from openai import OpenAI

        self._client = OpenAI(
            api_key=api_key,
            base_url=config.openai_base_url() or None,
            timeout=config.topics.timeout_seconds,
        )

    def call(self, model: str, effort: str | None, prompt: str, schema: dict, name: str) -> tuple[dict, int, int]:
        kwargs: dict[str, Any] = {}
        if effort:
            kwargs["reasoning"] = {"effort": effort}
        response = self._client.responses.create(
            model=model,
            input=prompt,
            text={"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
            **kwargs,
        )
        usage = getattr(response, "usage", None)
        return (
            json.loads(response.output_text),
            int(getattr(usage, "input_tokens", 0) or 0),
            int(getattr(usage, "output_tokens", 0) or 0),
        )


# ---------- input ----------


@dataclass
class Turn:
    facilitator: bool
    text: str


@dataclass
class Item:
    highlight_id: int
    conversation_id: int
    text: str
    previous: Turn | None
    next: Turn | None


def clip_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]) + " …"


def default_questions(cortico: Session) -> list[str]:
    """The snapshot's guide questions, as 'Shorthand: text' lines."""
    rows = cortico.scalars(select(GuideQuestion).order_by(GuideQuestion.id))
    return [f"{q.shorthand_code}: {q.text}" if q.shorthand_code else q.text for q in rows]


def neighbour_turns(
    snippets: list[Snippet], start: float, end: float, tolerance: float
) -> tuple[Snippet | None, Snippet | None]:
    """The last turn ending before `start` and the first starting after `end`.
    `snippets` is one conversation's turns in time order."""
    ends = [s.end_offset for s in snippets]
    i = bisect.bisect_right(ends, start + tolerance)
    previous = snippets[i - 1] if i > 0 else None
    starts = [s.start_offset for s in snippets]
    j = bisect.bisect_left(starts, end - tolerance)
    following = snippets[j] if j < len(snippets) else None
    return previous, following


def load_items(cortico: Session, tagging: Session, cfg: TopicsConfig) -> list[Item]:
    """Every snapshot highlight except facilitator-marked ones, with its neighbouring turns."""
    skip = marks.facilitator_ids(tagging)
    highlights = [h for h in cortico.scalars(select(Highlight).order_by(Highlight.id)) if h.id not in skip]
    conv_ids = {h.conversation_id for h in highlights}
    by_conv: dict[int, list[Snippet]] = defaultdict(list)
    for s in cortico.scalars(
        select(Snippet).where(Snippet.conversation_id.in_(conv_ids)).order_by(Snippet.start_offset, Snippet.order_index)
    ):
        by_conv[s.conversation_id].append(s)

    def turn(s: Snippet | None) -> Turn | None:
        return Turn(bool(s.is_facilitator_prompt), clip_words(s.text, cfg.context_max_words)) if s else None

    items = []
    for h in highlights:
        prev, nxt = neighbour_turns(by_conv[h.conversation_id], h.start_offset, h.end_offset, cfg.turn_tolerance_seconds)
        items.append(
            Item(h.id, h.conversation_id, clip_words(h.text, cfg.highlight_max_words), turn(prev), turn(nxt))
        )
    return items


# ---------- prompts ----------


def _questions_block(questions: list[str]) -> str:
    return "\n".join(f"- {q}" for q in questions) or "- (none)"


def read_instructions(questions: list[str], max_labels: int) -> str:
    return f"""You are helping a qualitative researcher find the topics people talk about in recorded small-group community conversations.

Each item below is one HIGHLIGHT from a conversation, with the speaker turn just before it and just after it for context.

For every item, give 1 to {max_labels} short topic labels (2 to 5 words each) naming WHAT THE HIGHLIGHT IS ABOUT: the subject matter, such as a domain of life, an institution, a place, a change or an event (for example "school funding", "local hospital closures", "phone use among teens").

Rules:
- Take labels ONLY from the HIGHLIGHT. The previous and next turns are there to explain what the highlight means; never label them.
- Labels describe the subject, not the speaker's feelings, stance or argument.
- The facilitator asks these guide questions in every conversation. They are the conversation's structure, not topics. Never give a label that only restates one of them (such as "community pride", "imagining the future", "what to tell others" or "library support for conversations"); label the subject the person actually talks about instead.
{_questions_block(questions)}
- Return every item, using its highlight_id exactly as given.
"""


def _turn_line(label: str, t: Turn | None) -> str:
    if t is None:
        return f"{label}: (none)"
    who = "facilitator" if t.facilitator else "participant"
    return f"{label} ({who}): {t.text}"


def read_prompt(instructions: str, batch: list[Item]) -> str:
    parts = [instructions, "ITEMS:"]
    for item in batch:
        parts.append(
            f"\n=== highlight_id {item.highlight_id} ===\n"
            f"{_turn_line('PREVIOUS TURN', item.previous)}\n"
            f"HIGHLIGHT: {item.text}\n"
            f"{_turn_line('NEXT TURN', item.next)}"
        )
    return "\n".join(parts)


def _group_prompt(members: list[tuple[str, str, int]], questions: list[str], target: str, feedback: str = "") -> str:
    lines = "\n".join(f"{mid} | {text} | {count}" for mid, text, count in members)
    return f"""You are helping a qualitative researcher build a TOPIC codebook from recorded small-group community conversations. A topic names what people talk about (a domain of life, an institution, a place, a change or an event), not what they feel or argue about it. Interpretive themes are derived later, so keep topics broad and descriptive.

Below are candidate topic labels drawn from highlights, as "id | label | number of highlights". Group them into {target}.

Rules:
- Each group is ONE clean subject category. Name it with a single noun or noun phrase (1 to 3 words), such as "Health", "Housing", "Faith" or "Public safety".
- Never join two subjects in a name: no "and", "&", "/", "+" or commas (not "Arts and gatherings", "Health and care" or "Work/commerce"). If two subjects seem to belong together, either make them separate groups or fold the smaller one into the single subject it is closest to, and name the group after that subject.
- Give each group a one- or two-sentence definition of that one subject, saying what belongs in it. Don't append a second subject ("Also covers ...").
- Put every id that fits into exactly one group, using the ids exactly as given. Prefer covering many highlights over covering many labels.
- The facilitator asks these guide questions in every conversation. A label that only restates one of them is structure, not a topic: list its id in question_echo_ids and put it in no group.
{_questions_block(questions)}
{feedback}
LABELS:
{lines}
"""


# ---------- read pass ----------


def prompt_hash(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _clean_labels(labels: Iterable[Any], max_labels: int) -> list[str]:
    out: list[str] = []
    for label in labels:
        if not isinstance(label, str):
            continue
        text = " ".join(label.split()).strip(" .").lower()
        if text and text not in out:
            out.append(text)
    return out[:max_labels]


def apply_read_output(output: dict, batch: list[Item], max_labels: int) -> tuple[dict[int, list[str]], list[str]]:
    """Labels per highlight in the batch; ids the model invented or answers it left empty are dropped."""
    wanted = {i.highlight_id for i in batch}
    labels: dict[int, list[str]] = {}
    warnings: list[str] = []
    for entry in output.get("items") or []:
        hid = entry.get("highlight_id")
        if hid not in wanted:
            warnings.append(f"Read pass returned unknown highlight id {hid!r}; ignored.")
            continue
        cleaned = _clean_labels(entry.get("labels") or [], max_labels)
        if cleaned and hid not in labels:
            labels[hid] = cleaned
    return labels, warnings


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, i: int, o: int) -> None:
        self.calls += 1
        self.input_tokens += i
        self.output_tokens += o


class ReadCache:
    """Read-pass labels per highlight, one JSON line each, for one prompt hash."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.labels: dict[int, list[str]] = {}
        if path.is_file():
            for line in path.read_text().splitlines():
                if line.strip():
                    row = json.loads(line)
                    self.labels[int(row["highlight_id"])] = row["labels"]

    def save(self, labels: dict[int, list[str]]) -> None:
        with self._lock, self.path.open("a") as f:
            for hid, ls in labels.items():
                self.labels[hid] = ls
                f.write(json.dumps({"highlight_id": hid, "labels": ls}) + "\n")


def read_pass(
    items: list[Item],
    instructions: str,
    cfg: TopicsConfig,
    client: TopicsClient,
    cache: ReadCache,
    usage: Usage,
    warnings: list[str],
    progress: Callable[[int, int], None] | None = None,
) -> dict[int, list[str]]:
    """Labels for every item not already cached. Items the model skips are retried once."""
    lock = threading.Lock()

    def run(batch: list[Item]) -> None:
        output, i, o = client.call(cfg.read_model, cfg.read_reasoning_effort, read_prompt(instructions, batch), READ_SCHEMA, "topic_labels")
        labels, warns = apply_read_output(output, batch, cfg.max_labels_per_highlight)
        cache.save(labels)
        with lock:
            usage.add(i, o)
            warnings.extend(warns)

    for attempt in range(2):
        todo = [i for i in items if i.highlight_id not in cache.labels]
        if not todo:
            break
        batches = [todo[k : k + cfg.batch_size] for k in range(0, len(todo), cfg.batch_size)]
        done = 0
        with ThreadPoolExecutor(max_workers=cfg.concurrency) as pool:
            for _ in pool.map(run, batches):
                done += 1
                if progress:
                    progress(done, len(batches))
    missing = [i.highlight_id for i in items if i.highlight_id not in cache.labels]
    if missing:
        warnings.append(f"{len(missing)} highlights got no labels after a retry: {missing[:20]}")
    return {i.highlight_id: cache.labels[i.highlight_id] for i in items if i.highlight_id in cache.labels}


# ---------- merge pass ----------


@dataclass
class Group:
    name: str
    definition: str
    labels: list[str]  # the read-pass labels it covers


def apply_group_output(
    output: dict, members: dict[str, list[str]], warnings: list[str]
) -> tuple[list[Group], list[str]]:
    """Groups with their member ids resolved to labels, and labels dropped as question echoes.
    Unknown ids are ignored; a member claimed twice stays with its first group."""
    taken: set[str] = set()
    echoes: list[str] = []
    for mid in output.get("question_echo_ids") or []:
        if mid in members and mid not in taken:
            taken.add(mid)
            echoes.extend(members[mid])
    groups: list[Group] = []
    for g in output.get("groups") or []:
        labels: list[str] = []
        for mid in g.get("member_ids") or []:
            if mid not in members:
                warnings.append(f"Merge returned unknown id {mid!r}; ignored.")
                continue
            if mid in taken:
                continue
            taken.add(mid)
            labels.extend(members[mid])
        name = " ".join((g.get("name") or "").split())
        if labels and name:
            groups.append(Group(name, (g.get("definition") or "").strip(), labels))
    unassigned = [mid for mid in members if mid not in taken]
    if unassigned:
        warnings.append(f"{len(unassigned)} merge inputs were left out of every group.")
    return groups, echoes


_COMPOUND = re.compile(r"\band\b|&|/|\+|,", re.IGNORECASE)


def compound_names(groups: list[Group]) -> list[str]:
    """Names that join two subjects ("Arts and gatherings", "Work/commerce")."""
    return [g.name for g in groups if _COMPOUND.search(g.name)]


def merge_pass(
    label_counts: Counter[str],
    questions: list[str],
    cfg: TopicsConfig,
    client: TopicsClient,
    usage: Usage,
    warnings: list[str],
) -> tuple[list[Group], list[str]]:
    """Topics and the labels dropped as question echoes. Merges in stages while the inputs
    exceed merge_chunk_labels, then once into min_topics..max_topics topics."""
    groups = [Group(label, "", [label]) for label, _ in label_counts.most_common()]
    echoes: list[str] = []
    while True:
        final = len(groups) <= cfg.merge_chunk_labels
        chunks = [groups] if final else [groups[k : k + cfg.merge_chunk_labels] for k in range(0, len(groups), cfg.merge_chunk_labels)]
        next_groups: list[Group] = []
        for chunk in chunks:
            members = {f"L{n}": g.labels for n, g in enumerate(chunk, 1)}
            rows = [
                (f"L{n}", f"{g.name} — {g.definition}" if g.definition else g.name, sum(label_counts[x] for x in g.labels))
                for n, g in enumerate(chunk, 1)
            ]
            target = (
                f"between {cfg.min_topics} and {cfg.max_topics} broad topics that together cover the whole set of conversations"
                if final
                else f"about {max(cfg.max_topics * 2, len(chunk) // 20)} intermediate groups (finer than the final topics)"
            )
            feedback = ""
            for attempt in range(2):
                output, i, o = client.call(
                    cfg.merge_model, cfg.merge_reasoning_effort, _group_prompt(rows, questions, target, feedback), GROUP_SCHEMA, "topic_groups"
                )
                usage.add(i, o)
                attempt_warnings: list[str] = []
                g2, e2 = apply_group_output(output, members, attempt_warnings)
                compound = compound_names(g2) if final else []
                if not compound or attempt == 1:
                    break
                feedback = (
                    "\nA previous answer joined two subjects in these names: "
                    + "; ".join(f'"{n}"' for n in compound)
                    + ". Split each into separate single-subject groups, or fold it into the one subject it is closest to.\n"
                )
            warnings.extend(attempt_warnings)
            if compound:
                warnings.append(f"Topic names still join two subjects after a retry: {compound}")
            next_groups.extend(g2)
            echoes.extend(e2)
        if final:
            return next_groups, echoes
        if len(next_groups) >= len(groups):
            raise RuntimeError("A merge stage did not reduce the number of groups; stopping.")
        groups = next_groups


# ---------- output ----------


def build_topics(
    groups: list[Group],
    labels_by_highlight: dict[int, list[str]],
    items: list[Item],
    conv_project: dict[int, int | None],
    project_names: dict[int, str],
    examples_per_topic: int,
) -> list[dict]:
    """Each topic's highlights, per-project counts and example highlights."""
    topic_of = {label: n for n, g in enumerate(groups) for label in g.labels}
    item_by_id = {i.highlight_id: i for i in items}
    hits: dict[int, Counter[int]] = defaultdict(Counter)  # topic -> highlight -> matching labels
    for hid, labels in labels_by_highlight.items():
        for label in labels:
            if label in topic_of:
                hits[topic_of[label]][hid] += 1
    topics = []
    for n, g in enumerate(groups):
        hids = sorted(hits[n])
        per_project: Counter[str] = Counter()
        for hid in hids:
            pid = conv_project.get(item_by_id[hid].conversation_id)
            per_project[project_names.get(pid, "(no project)") if pid is not None else "(no project)"] += 1
        # Most-matching highlights first, one per conversation, so examples are varied.
        ranked = sorted(hids, key=lambda h: (-hits[n][h], h))
        examples, seen = [], set()
        for hid in ranked:
            conv = item_by_id[hid].conversation_id
            if conv in seen:
                continue
            seen.add(conv)
            examples.append(hid)
            if len(examples) == examples_per_topic:
                break
        topics.append(
            {
                "name": g.name,
                "definition": g.definition,
                "labels": sorted(set(g.labels), key=g.labels.index),
                "highlight_ids": hids,
                "project_counts": dict(per_project.most_common()),
                "example_highlight_ids": examples,
            }
        )
    topics.sort(key=lambda t: -len(t["highlight_ids"]))
    return topics


def import_file(topics: list[dict], highlight_text: dict[int, str], conv_of: dict[int, int], ai_metadata: dict, saved_at: str) -> dict:
    """The topic codebook in the shape services/codebook_import.py reads (kind "topics")."""
    codes = []
    for n, t in enumerate(topics, 1):
        codes.append(
            {
                "id": f"topic-{n}",
                "name": t["name"],
                "definition": t["definition"],
                "exemplars": [
                    {
                        "conversation_id": conv_of[hid],
                        "evidence": [{"snippet_id": None, "conversation_id": conv_of[hid], "text": highlight_text[hid]}],
                    }
                    for hid in t["example_highlight_ids"]
                ],
                "ai_metadata": ai_metadata,
                "topic_report": {
                    "highlight_count": len(t["highlight_ids"]),
                    "project_counts": t["project_counts"],
                    "example_highlight_ids": t["example_highlight_ids"],
                    "labels": t["labels"],
                },
            }
        )
    return {"kind": "topics", "version": 1, "last_saved": saved_at, "codes": codes}


@dataclass
class RunResult:
    run_id: str
    run_dir: Path
    topics: list[dict]
    highlights: int
    labelled: int
    uncovered_conversations: list[int]
    echo_labels: list[str]
    usage_read: Usage
    usage_merge: Usage
    warnings: list[str]


def run(
    cortico: Session,
    tagging: Session,
    client: TopicsClient,
    questions: list[str],
    run_id: str | None = None,
    limit: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> RunResult:
    """The whole pipeline. Writes data/topics/<run_id>/ and returns the summary.
    Raises TopicCountError after saving the merge output when the topic count is out of range."""
    cfg = get_config().topics
    now = datetime.now(timezone.utc)
    run_id = run_id or now.strftime("%Y%m%d-%H%M%S")
    run_dir = cfg.dir_abspath / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    items = load_items(cortico, tagging, cfg)
    if limit:
        items = items[:limit]
    instructions = read_instructions(questions, cfg.max_labels_per_highlight)
    read_hash = prompt_hash(
        PROMPT_VERSION, instructions, cfg.read_model, cfg.read_reasoning_effort, cfg.highlight_max_words, cfg.context_max_words, cfg.turn_tolerance_seconds
    )
    cache = ReadCache(cfg.dir_abspath / "read_cache" / f"{read_hash}.jsonl")
    cache.path.parent.mkdir(parents=True, exist_ok=True)
    usage_read, usage_merge = Usage(), Usage()
    labels = read_pass(items, instructions, cfg, client, cache, usage_read, warnings, progress)
    (run_dir / "labels.json").write_text(json.dumps({str(k): v for k, v in labels.items()}, indent=1))

    counts: Counter[str] = Counter(label for ls in labels.values() for label in ls)
    groups, echoes = merge_pass(counts, questions, cfg, client, usage_merge, warnings)
    (run_dir / "merge.json").write_text(json.dumps({"groups": [asdict(g) for g in groups], "question_echo_labels": echoes}, indent=1))

    conv_project = {c.id: c.project_id for c in cortico.scalars(select(Conversation))}
    project_names = {p.id: p.name for p in cortico.scalars(select(Project))}
    topics = build_topics(groups, labels, items, conv_project, project_names, cfg.examples_per_topic)
    highlighted = {i.conversation_id for i in items}
    uncovered = sorted(cid for cid in conv_project if cid not in highlighted)

    merge_hash = prompt_hash(PROMPT_VERSION, _group_prompt([], questions, ""), cfg.merge_model, cfg.merge_reasoning_effort)
    ai_metadata = {
        "pipeline": "scripts/suggest_topics.py",
        "prompt_version": PROMPT_VERSION,
        "run_id": run_id,
        "read_model": cfg.read_model,
        "read_reasoning_effort": cfg.read_reasoning_effort,
        "merge_model": cfg.merge_model,
        "merge_reasoning_effort": cfg.merge_reasoning_effort,
        "read_prompt_hash": read_hash,
        "merge_prompt_hash": merge_hash,
        "question_instructions_hash": prompt_hash(questions),
    }
    result = RunResult(run_id, run_dir, topics, len(items), len(labels), uncovered, echoes, usage_read, usage_merge, warnings)
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                **ai_metadata,
                "created_at": now.isoformat(),
                "questions": questions,
                "highlights": len(items),
                "labelled": len(labels),
                "distinct_labels": len(counts),
                "uncovered_conversation_ids": uncovered,
                "usage_read": asdict(usage_read),
                "usage_merge": asdict(usage_merge),
                "warnings": warnings,
                "topics": topics,
            },
            indent=1,
        )
    )
    if not cfg.min_topics <= len(topics) <= cfg.max_topics:
        raise TopicCountError(
            f"The merge produced {len(topics)} topics; config allows {cfg.min_topics} to {cfg.max_topics}. "
            f"See {run_dir / 'merge.json'}. Re-running reuses the cached read pass."
        )
    item_by_id = {i.highlight_id: i for i in items}
    full_text = {h.id: h.text for h in cortico.scalars(select(Highlight).where(Highlight.id.in_([e for t in topics for e in t["example_highlight_ids"]])))}
    data = import_file(topics, full_text, {hid: item_by_id[hid].conversation_id for hid in item_by_id}, ai_metadata, now.isoformat())
    (run_dir / "topic_codebook.json").write_text(json.dumps(data, indent=1))
    return result


def estimate(items: list[Item], questions: list[str], cfg: TopicsConfig) -> dict:
    """Rough input tokens for the read pass (characters / 4)."""
    instructions = read_instructions(questions, cfg.max_labels_per_highlight)
    batches = [items[k : k + cfg.batch_size] for k in range(0, len(items), cfg.batch_size)]
    chars = sum(len(read_prompt(instructions, b)) for b in batches)
    return {"highlights": len(items), "read_calls": len(batches), "read_input_tokens": chars // 4}
