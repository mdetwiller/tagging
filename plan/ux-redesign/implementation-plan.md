# Tagging UX Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the Tagging app's code list and code page around the ranked flows in the design (card-deck review, stage-specific pages, three-way verdicts, banded spot-check), with the backend changes they need.

**Architecture:** Backend tasks first (each TDD against `backend/tests`), adding fields and endpoints without changing existing response keys that other screens still read. Then frontend tasks that replace `ReviewPane`'s sections with a header + deck (Reviewing) or header + bands (Tagged), using a few shared components. Removals and the `CLAUDE.md` update come last.

**Tech Stack:** FastAPI + SQLAlchemy + pydantic (Python 3, `from __future__ import annotations`), pytest; React 19 + Vite + TypeScript, oxlint. No frontend test framework.

**Spec:** `plan/ux-redesign/design.md` (sections 5–8b are binding), with `plan/ux-redesign/backend-impact.md` for code locations and `plan/ux-redesign/prototype.html` for layout. Where the prototype and `design.md` differ, `design.md` wins.

## Global Constraints

- Work on branch `ux-redesign` (create it from `main` in Task 0). Never push, open a PR or merge unless the researcher asks.
- Every rule in the repo's `CLAUDE.md` applies. In particular: no new or changed column on an existing table (this plan needs none; stop and ask if you think one is needed); rows in `coding`, `code_revision`, `highlight_mark`, `code_completion` and the other listed tables are never deleted; settings live in `backend/config.yaml`; Python modules start with `from __future__ import annotations`.
- Tests never call the network. Fake Jev with `FakeJev` + `monkeypatch.setattr(search_run, "HttpJevClient", lambda: client)`, drift with `FakeDriftClient`, embeddings with a `FakeClient` that has `embed(texts) -> (vectors, tokens)`.
- Never trigger a live paid call (Jev run, drift draft, proposal score, embeddings) while building or checking. Manual checks run against a copy of the database: `cp db/tagging.db /tmp/tagging-ux.db && cd backend && TAGGING_DB_PATH=/tmp/tagging-ux.db .venv/bin/uvicorn app.main:app --port 8010`, frontend `cd frontend && npm run dev` (http://localhost:5176). Stop the backend with `lsof -ti tcp:8010 -sTCP:LISTEN | xargs kill`.
- Backend test command: `cd backend && .venv/bin/python -m pytest -q` (353 tests passing before this work). Frontend check: `cd frontend && npx tsc -b --noEmit && npm run lint && npm run build` (lint exits 0 with no warnings).
- Copy is fixed where the design gives it: "Check for drift", "Keep going", "Tag all highlights", "Mark complete", "Dismiss flag", "Test with Jev" / "Test again", "Accept selected", "Dismiss", "Run sample (200 highlights)", "Find more for this code", "Rerun sample", "Run sample", "+ add code", "Judged (N)", "N of M left", "All N judged", "Scroll for the rest of this highlight ↓", "You said: …", "Jev said 0.82 · tagged", "Accepting a new definition marks this code Out of date: you'll bulk tag it again. A threshold-only change does not."
- Verdict control order everywhere: ☆ · Yes · Edge case · No · F. Nothing a tester uses goes behind a ⋯ menu.
- Each frontend task ends by checking the screen in the browser against the matching prototype tab, and saying what was and wasn't checked.

## Review Focus

1. **Edge case, star and No interact.** Edge case and star are mutually exclusive (star = best example, edge = weak but in): marking Edge case clears a star; starring clears the edge flag; No clears both. A test in Task 1.
2. **A score band with no highlights, or below a high threshold.** With threshold 0.7 the 0.65 and 0.55 bands lie under it; with sparse data a band can be empty. Bands under the threshold are omitted; empty bands are returned with no rows and the checklist counts only bands that have rows. A test in Task 7; the checklist rule in Task 17.
3. **Re-embed fails** (no key, network down). The edit or accept must still save; the code's query stays stale and Find more shows its existing 409 message. A test in Task 11.
4. **A highlight Jev never answered** (`ai_probability` null). After a verdict the card says "Jev has no answer for this highlight", never "Jev said null"; the unlock streak skips it (existing). Checked in Task 15.
5. **The same highlight judged twice in one session**, or judged then changed. The session count is a set of highlight ids, so it counts once; it resets only on "Check for drift". Checked in Task 15.

---

### Task 0: Branch

- [ ] **Step 1:** `git checkout -b ux-redesign` from a clean `main`. Expected: `git status` clean on `ux-redesign`.

### Task 1: Edge-case flag on verdicts

**Files:**
- Modify: `backend/app/services/marks.py`, `backend/app/schemas.py:46`, `backend/app/services/judgments.py` (`judge`, `star`, `row_builder`), `backend/app/routers/review.py` (`POST /judgments`), `backend/app/services/export.py:196`
- Test: `backend/tests/test_judgments.py`, `backend/tests/test_export.py`

**Interfaces:**
- Produces: `marks.EDGE_CASE = "edge_case"`; `marks.edge_case_ids(db: Session, code_id: int) -> list[int]` (per code, oldest first, like `starred_ids`); `JudgmentRequest.edge_case: bool = False`; `judgments.judge(db, code_id, highlight_ids, applied, db_c=None, edge_case: bool = False) -> int`; every row from `row_builder` gains `"edge_case": bool`; export `x_tagging.codes[].edge_case_highlight_ids: list[int]`.

- [ ] **Step 1: Write the failing tests** in `test_judgments.py`:
  - `test_edge_case_stored_as_yes_with_flag`: `judge(db, code, [h], True, edge_case=True)`; `latest_by_pair(...)[(code, h)].human == "applied"`; `marks.edge_case_ids(db, code) == [h]`.
  - `test_no_clears_edge_case`: edge yes, then `judge(..., False)`; `edge_case_ids == []`.
  - `test_plain_yes_clears_edge_case`: edge yes, then `judge(..., True)`; `edge_case_ids == []`.
  - `test_edge_case_and_star_exclusive`: `star(db, code, h, True)` then `judge(..., True, edge_case=True)` → `starred_ids == []`, `edge_case_ids == [h]`; then `star(db, code, h, True)` → `edge_case_ids == []`.
  - `test_edge_case_counts_as_yes_for_agreement`: AI 0.9 + edge yes → `agreement(db, code)["both_yes"] == 1`.
  - `test_review_rows_carry_edge_case`: the row for `h` in `review(...)` has `edge_case is True`.
  - In `test_export.py`: `test_export_lists_edge_cases`: the code's `edge_case_highlight_ids == [h]`.
- [ ] **Step 2:** Run `cd backend && .venv/bin/python -m pytest tests/test_judgments.py tests/test_export.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** Edge marks are per code, like stars: extend `_current`'s per-code filter to `kind in (STAR, EDGE_CASE)`. In `judge`: on `applied=False` write `EDGE_CASE` inactive (beside the existing unstar); on `applied=True` write `EDGE_CASE` active iff `edge_case`, and when `edge_case` also unstar. In `star(..., starred=True)` clear `EDGE_CASE`. Pass `body.edge_case` through the route. Add `edge_case` to rows from `marks.edge_case_ids` (one query per `row_builder` call).
- [ ] **Step 4:** Run the same command. Expected: PASS. Then the full suite: PASS.
- [ ] **Step 5:** `git commit -am "Store edge-case verdicts as a yes with a per-code mark"`

### Task 2: Edge cases as Jev boundary examples

**Files:**
- Modify: `backend/app/config.py` (`JevConfig`), `backend/config.yaml` (`jev:`), `backend/app/services/jev.py:40`, `backend/app/services/search_run.py:65-125`
- Test: `backend/tests/test_jev.py`, `backend/tests/test_search_run.py`

**Interfaces:**
- Consumes: `marks.edge_case_ids` (Task 1).
- Produces: `JevConfig.max_edge_examples: int = 3` and `max_edge_examples: 3  # edge cases per code; Jev sees them as borderline examples that still fit` in `config.yaml`; `build_instructions(..., starred: Sequence[str] = (), boundary: Sequence[str] = ()) -> str`.

- [ ] **Step 1: Write the failing tests:** `test_build_instructions_boundary_section` (a `boundary=["short text"]` call contains the heading `Borderline examples that still fit:` and the text; with `boundary=()` the heading is absent). `test_code_instructions_sends_edge_cases_once` in `test_search_run.py`: an edge-case highlight's text appears under the boundary heading and not in the accepted examples; with 5 edge cases only the 3 newest appear.
- [ ] **Step 2:** Run both files. Expected: FAIL.
- [ ] **Step 3: Implement.** `code_instructions` reads `edge_case_ids`, keeps the newest `max_edge_examples`, passes their texts as `boundary`, and adds their ids to `_human_examples(..., skip=...)`. Facilitator turns are excluded (existing rule).
- [ ] **Step 4:** Run the two files, then the full suite. Expected: PASS.
- [ ] **Step 5:** `git commit -am "Send edge cases to Jev as borderline examples"`

### Task 3: Drift prompt: edge flags and corrections first

**Files:**
- Modify: `backend/app/services/bulk_state.py:129` (`corrections`), `backend/app/services/drift.py:157-268`
- Test: `backend/tests/test_drift.py`, `backend/tests/test_bulk_state.py`

**Interfaces:**
- Produces: `bulk_state.corrections(db_t: Session, code_id: int, ignore_dismissed: bool = False) -> list[int]`; `drift._judged_examples(...)` returns `list[tuple[int, str, float | None, bool]]` (last item: edge case).

- [ ] **Step 1: Write the failing tests:** `test_corrections_ignoring_dismissal` (after `completion.dismiss_flag`, `corrections(db, code) == []` but `corrections(db, code, ignore_dismissed=True)` still lists the overturned highlights). `test_prompt_lists_corrections_first` (a code with a done bulk run, two sample disagreements and one correction: in `build_prompt(...)` the correction's text appears before both sample disagreements, under a heading `Corrections since the bulk run (weigh these most):`). `test_prompt_marks_edge_cases` (a disagreeing edge case's line ends with `[edge case: belongs, but borderline]`). `test_dismissed_corrections_still_first` (dismiss the flag; ordering unchanged).
- [ ] **Step 2:** Run both files. Expected: FAIL.
- [ ] **Step 3: Implement.** Drafting still requires at least one disagreement (an edge case Jev agrees with triggers nothing). Order disagreeing ids as `corrections(..., ignore_dismissed=True)` first, then the rest. Keep `CHANGE_FIELDS`, caps and `_validate` unchanged.
- [ ] **Step 4:** Run, then the full suite. Expected: PASS.
- [ ] **Step 5:** `git commit -am "Put corrections first and flag edge cases in drift prompts"`

### Task 4: Unlock explanation

**Files:**
- Modify: `backend/app/services/bulk_unlock.py:72-126`
- Test: `backend/tests/test_bulk_unlock.py`

**Interfaces:**
- Produces: `unlock_status` adds `streak_breaker: {"highlight_id": int, "human": bool, "ai_probability": float} | None`, `changed_at: str | None` (ISO), `change_kind: "revision" | "rules" | None` (which table held the newest change event).

- [ ] **Step 1: Write the failing tests** (reuse `_verdicts`, `_revision`): `test_streak_breaker_reported` (verdicts agree, agree, disagree on h3, agree, agree → `streak == 2`, `streak_breaker["highlight_id"] == h3`, `human` and `ai_probability` match). `test_no_breaker_on_clean_streak` (`streak_breaker is None`). `test_changed_at_reported` (after `_revision`, `changed_at` is that revision's time and `change_kind == "revision"`).
- [ ] **Step 2:** Run `tests/test_bulk_unlock.py`. Expected: FAIL.
- [ ] **Step 3: Implement** by recording the row where the streak loop breaks; skip rows with no Jev call as today.
- [ ] **Step 4:** Run, then the full suite. Expected: PASS.
- [ ] **Step 5:** `git commit -am "Explain unlock progress: streak breaker and last change"`

### Task 5: Code list data in the overview

**Files:**
- Modify: `backend/app/services/bulk_state.py:241` (`overview`), `backend/config.yaml` (`correction_warn_at: 5`)
- Test: `backend/tests/test_bulk_state.py`

**Interfaces:**
- Consumes: `bulk_unlock.unlock_status` (Task 4).
- Produces: each `GET /bulk/overview` entry adds `unlock: {"judged_since_refinement", "needed", "streak", "streak_needed"}`, `agreement: {"n": int, "percent_match": float | None}` (from `unlock_status`, i.e. the latest version), `tags: int` (non-facilitator highlights whose final is yes), `corpus_total: int`, `has_sample: bool`.

- [ ] **Step 1: Write the failing tests:** `test_overview_unlock_and_agreement` (four agreeing verdicts → `unlock.streak == 4`, `agreement.n == 4`, `percent_match == 1.0`). `test_overview_tags_count` (two final-yes highlights, one facilitator-marked yes → `tags == 2`). `test_overview_warns_at_five` (4 corrections → `warn is False`; 5 → `True`).
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement** reusing `review_counts_many` for `tags` and `corpus_total`, and `judgments.current_samples` for `has_sample`. Keep existing keys.
- [ ] **Step 4:** Run, then the full suite. Expected: PASS.
- [ ] **Step 5:** `git commit -am "Add unlock, agreement and tag counts to the bulk overview"`

### Task 6: Single-code sample run

**Files:**
- Modify: `backend/app/schemas.py:35` (`RunRequest`), `backend/app/routers/runs.py:17`, `backend/app/services/search_run.py` (`start_run`, `_check_can_start`, new `_code_sample`)
- Test: `backend/tests/test_search_run.py`

**Interfaces:**
- Produces: `RunRequest.sample: bool = False`; `search_run.start_run(scope_code_id: int | None, rescore_sample: bool = False, fresh_sample: bool = False) -> int`; `_code_sample(db_c, db_t, run_id: int, code_id: int, client: JevClient, rng: random.Random) -> None`. Summary: `kind "sample"`, `code_id`, `codes` holding only that code. `POST /runs {"code_id": X, "sample": true}`.

- [ ] **Step 1: Write the failing tests** with `FakeJev`: `test_code_sample_asks_only_that_code` (every request body asks one question, for code A; `search.sample_size` requests). `test_code_sample_becomes_only_that_codes_sample` (after an all-codes sample, a code sample for A changes `current_samples` for A only; B's current sample run id is unchanged). `test_code_sample_refused_while_running` (409 via the existing running-run check). `test_code_sample_skips_facilitator_turns`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement** modelled on `_rescore_sample` (one code) with `_sample`'s fresh random draw; route `sample=true` with `code_id` to `fresh_sample=True`.
- [ ] **Step 4:** Run, then the full suite. Expected: PASS.
- [ ] **Step 5:** `git commit -am "Add a fresh sample run for a single code"`

### Task 7: Spot-check by score band

**Files:**
- Modify: `backend/app/config.py` (`BulkConfig`), `backend/config.yaml` (`bulk:`), `backend/app/services/bulk_state.py:301` (`spot_check`), `backend/app/routers/bulk.py:70`
- Test: `backend/tests/test_bulk_state.py`

**Interfaces:**
- Produces: `BulkConfig` replaces `spot_check_above`, `spot_check_below`, `spot_check_band` with `spot_check_bands: list[float] = [0.95, 0.85, 0.75, 0.65, 0.55]`, `spot_check_per_band: int = 5`, `spot_check_band_halfwidth: float = 0.05`, `spot_check_below_threshold: int = 5`; `spot_check(...)` returns `{"bands": [{"center": float, "rows": list[dict]}], "below_threshold": list[dict]}`. The router seeds the RNG with the current bulk run id so a refetch returns the same draw.

- [ ] **Step 1: Write the failing tests:** `test_bands_draw_by_score` (rows in the 0.95 band have Jev p within 0.90–1.00 from the current bulk run; at most 5 each). `test_bands_under_threshold_omitted` (threshold 0.7 → no 0.65 or 0.55 band; the 0.75 band keeps only p ≥ 0.7). `test_empty_band_returned_empty` (no p near 0.85 → band present with `rows == []`). `test_below_threshold_group` (5 rows with p < threshold). `test_same_seed_same_draw` (two calls with `random.Random(run_id)` return the same ids). `test_judged_and_facilitator_left_out`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement**, keeping `mark_complete` and `_spot_check` unchanged (they take ids).
- [ ] **Step 4:** Run, then the full suite (update any test that read the removed settings). Expected: PASS.
- [ ] **Step 5:** `git commit -am "Draw the spot-check by score band"`

### Task 8: Cross-code corrections

**Files:**
- Modify: `backend/app/routers/bulk.py`, `backend/app/services/bulk_state.py`
- Test: `backend/tests/test_bulk_state.py`

**Interfaces:**
- Produces: `bulk_state.all_corrections(db_t, db_c) -> list[dict]` → `GET /bulk/corrections` returns `{"codes": [{"code_id": int, "name": str, "rows": list[dict]}]}` for complete codes whose flag count (dismissal respected) is above 0.

- [ ] **Step 1:** `test_all_corrections_lists_complete_codes_only` and `test_all_corrections_respects_dismissal`. Run. Expected: FAIL.
- [ ] **Step 2:** Implement over `bulk_corrections`. Run, then the full suite. Expected: PASS.
- [ ] **Step 3:** `git commit -am "List corrections on finished codes across the codebook"`

### Task 9: Code versions and verdict history

**Files:**
- Create: `backend/app/services/code_versions.py`
- Modify: `backend/app/routers/codebook.py` (new routes)
- Test: `backend/tests/test_code_versions.py`

**Interfaces:**
- Produces:
  - `code_versions.list_versions(db: Session, code_id: int) -> list[dict]`: each `{"version": int, "at": str, "summary": str, "changes": [{"field": str, "before": str | None, "after": str | None}]}`, oldest first, version 1 = import / creation.
  - `code_versions.version_at(db: Session, code_id: int, when: datetime) -> int`.
  - `GET /codes/{id}/versions` → `list_versions`; `GET /codes/{id}/highlights/{hid}/history` → `{"verdicts": [{"applied": bool, "edge_case": bool, "at": str, "version": int}]}` (human rows only, oldest first).
- Version rule: a new version starts at each change event `bulk_unlock.last_change_at` counts (a name or definition `code_revision`, or a `code_rules` row); rows written within 1 second of each other are one version; threshold and status revisions are listed in the `changes` of the version they fall in. Summary: the accepted proposal's `change_type` when one was applied then ("Widen: definition, include rule"), else "Edited: definition" / "Restored".

- [ ] **Step 1: Write the failing tests:** `test_versions_group_accept_rows` (an accept writing a definition revision and a rules row → one version). `test_threshold_edit_not_a_new_version`. `test_version_count_matches_unlock_window` (the newest version's `at` equals `unlock_status(...)["changed_at"]`). `test_history_lists_verdicts_with_versions` (yes, then a definition edit, then no → two entries with versions 1 and 2). `test_history_edge_flag` (edge yes → `edge_case is True`).
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement**; `edge_case` at each verdict is the newest `edge_case` mark row for that code and highlight written at or before the verdict.
- [ ] **Step 4:** Run, then the full suite. Expected: PASS.
- [ ] **Step 5:** `git commit -am "Add code versions and per-highlight verdict history"`

### Task 10: Proposal disagreement rows and the review deck

**Files:**
- Modify: `backend/app/routers/drift.py`, `backend/app/services/drift.py`, `backend/app/services/judgments.py:325` (`review`)
- Test: `backend/tests/test_drift_decide.py`, `backend/tests/test_judgments.py`

**Interfaces:**
- Produces: `GET /proposals/{id}/disagreements` → `{"rows": list[dict]}` (`row_builder` rows for the proposal's disagreement ids, with current verdict and `edge_case`). `review(...)` adds `"deck": list[dict]`: the current sample's highlights plus find-more highlights Jev scored at or above the threshold, unjudged first, each group in a stable shuffled order seeded by the sample run id; existing keys stay (`below_threshold` keeps find-more's below-threshold rows).

- [ ] **Step 1: Write the failing tests:** `test_disagreement_rows` (rows match the proposal's ids, carry `text`, `human`, `ai_probability`, `edge_case`). `test_deck_merges_sample_and_find_more_yes` (sample found + random + find-more yes are in `deck`; find-more no is not). `test_deck_unjudged_first`. `test_deck_order_stable` (two calls, same order).
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run, then the full suite. Expected: PASS.
- [ ] **Step 5:** `git commit -am "Serve proposal disagreement rows and a merged review deck"`

### Task 11: Automatic code re-embed

**Files:**
- Modify: `backend/app/services/embeddings.py` (new `embed_codes`), `backend/app/routers/codebook.py` (`patch_code`, `add_code`), `backend/app/routers/drift.py` (`accept`, `rollback`), `backend/tests/conftest.py`, `CLAUDE.md` §4
- Test: `backend/tests/test_embeddings.py`, `backend/tests/test_codebook_edit.py`

**Interfaces:**
- Produces: `embeddings.embed_codes(db_t: Session, client: EmbeddingClient, code_ids: list[int]) -> int` (tokens used; clears `query_stale` for those codes); `routers` call `_reembed(code_ids)`, which builds `embeddings.OpenAIEmbeddingClient()`, calls `embed_codes`, and logs and returns on any exception. Conftest adds an autouse `_no_live_embeddings` fixture that makes `embeddings.OpenAIEmbeddingClient` raise.

- [ ] **Step 1: Write the failing tests:** `test_embed_codes_refreshes_one_query` (FakeClient; only that code's vector changes; `query_stale` cleared; returns tokens). `test_patch_definition_reembeds` (monkeypatch `OpenAIEmbeddingClient` to the fake; PATCH definition → fake called with that code's text; `query_stale` False). `test_patch_threshold_does_not_reembed`. `test_reembed_failure_keeps_edit` (the default raising client: PATCH returns 200, definition saved, `query_stale` True).
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement**, reusing `_code_texts` and `_merge`. In `CLAUDE.md` §4, change the `POST /embeddings` row to say a name or definition edit, a new code, an accept or a rollback re-embeds that one code automatically (a few hundred tokens), approved by the researcher on 2026-12-06; the full embed still needs `{"confirm": true}`.
- [ ] **Step 4:** Run, then the full suite. Expected: PASS.
- [ ] **Step 5:** `git commit -am "Re-embed a code's query automatically after it changes"`

### Task 12: Shared frontend components

**Files:**
- Create: `frontend/src/components/VerdictControl.tsx`, `frontend/src/components/ClampText.tsx`, `frontend/src/components/CodeStatus.tsx`
- Modify: `frontend/src/lib/types.ts` (`Row.edge_case: boolean`, `HumanDecision` unchanged), `frontend/src/lib/api.ts` (`judge` body gains `edge_case?: boolean`)

**Interfaces:**
- Produces:
  - `VerdictControl({ row: Row, codeId: number, size?: "large" | "small", onChanged(row: Row): void })`: ☆ · Yes · Edge case · No · F; calls `api.judge` (with `edge_case`), `api.star`, `api.setFacilitator`; enforces star / edge exclusivity locally to match Task 1.
  - `ClampText({ text: string, lines?: number })`: two-line clamp, "more" / "less", text click toggles unless text is selected, toggle hidden when nothing is cut off.
  - `CodeStatus` exports `StatusDot({ status: CodeStage })`, `UnlockDots({ count: number, ready: boolean })`, `CountPill({ count: number, stage: CodeStage })`, and `type CodeStage = "reviewing" | "ready" | "tagged" | "finished" | "out_of_date"`, plus `stageOf(entry: BulkOverviewEntry): CodeStage` (locked → reviewing, ready → ready, done and not complete → tagged, complete → finished, stale → out_of_date, running → tagged, interrupted → ready).
- [ ] **Step 1:** Implement the three files and the type change; colours and sizes from `prototype.html`.
- [ ] **Step 2:** Run the frontend check. Expected: tsc, lint and build pass with no warnings.
- [ ] **Step 3:** `git commit -am "Add shared verdict, clamp and status components"`

### Task 13: Code list

**Files:**
- Modify: `frontend/src/components/CodeList.tsx`, `frontend/src/lib/types.ts` (`BulkOverviewEntry` adds `unlock`, `agreement`, `tags`, `corpus_total`, `has_sample` from Task 5), `frontend/src/lib/api.ts` (`allCorrections()` for Task 8)
- Create: `frontend/src/components/CorrectionsTray.tsx`

**Interfaces:**
- Consumes: Task 12 components; `GET /bulk/overview` (Task 5); `GET /bulk/corrections` (Task 8).
- [ ] **Step 1:** Rebuild per `design.md` 5.2: "N of M codes finished" bar; "In progress" then collapsed "Finished (N)"; fixed columns (dot, name, flag slot, dots-or-pill, right-aligned percent with "—"); amber flag on finished codes with `warn`, hover "N corrections"; `CorrectionsTray` under Finished opening only corrected highlights with `VerdictControl` and the "You said" eyebrow. Remove the edit form's "Move to…" select and "+ child".
- [ ] **Step 2:** Frontend check. Expected: pass.
- [ ] **Step 3:** Browser check against prototype tab 2's sidebar on the copied database: columns align for all codes, hovers read as designed. Say what was checked.
- [ ] **Step 4:** `git commit -am "Rebuild the code list around status, progress and counts"`

### Task 14: Code header (both stages)

**Files:**
- Create: `frontend/src/components/CodeHeader.tsx`, `frontend/src/components/InlineEdit.tsx`, `frontend/src/components/VersionsList.tsx`
- Modify: `frontend/src/lib/api.ts` (`codeVersions(id)`, `startRun(codeId?, rescoreSample = false, sample = false)`), `frontend/src/lib/types.ts` (`CodeVersion`, `BulkUnlock` adds Task 4 fields)

**Interfaces:**
- Consumes: Tasks 4, 6, 9, 11.
- Produces: `CodeHeader({ code, stage: CodeStage, overview: BulkOverviewEntry, unlock: BulkUnlock, sessionCount: number, onCheckDrift(): void, onEdited(): void, children?: ReactNode })` where `children` is the proposal panel slot (Task 16).
- [ ] **Step 1:** Implement per `design.md` 5.3 and 5.5: name, definition and threshold through `InlineEdit` (PATCH on blur or Enter, Escape cancels; threshold validated 0–1); agreement (latest version, n on hover); unlock ring with the hover text built from `unlock` (both conditions, which is counting, and the breaker: "restarted at #id: you said No, Jev said Yes"); "version N" opening `VersionsList` (word-highlighted diff of before/after; Roll back links stay with the proposal history); read-only include / exclude rules under the definition; Reviewing buttons ("Check for drift" filled, "Find more for this code", "Rerun sample" or "Run sample" when `has_sample` is false, which calls `startRun(id, false, true)`); Ready replaces the filled button with "Tag all highlights"; Out of date shows "Bulk tags are out of date (N tagged before the change)"; Tagged stage shows "A / total highlights tagged", "⚑ N corrections ▾", "Check for drift" quiet and "Mark complete" filled. While a bulk run is running, the header shows its progress bar with Cancel (existing `cancelRun`); an interrupted run shows Resume (existing `resumeRun`). Header items `white-space: nowrap`, the row wraps between items.
- [ ] **Step 2:** Frontend check. Expected: pass.
- [ ] **Step 3:** Browser check against prototype tabs 2 and 4 headers. Say what was checked.
- [ ] **Step 4:** `git commit -am "Add the code header with inline edits, unlock ring and versions"`

### Task 15: Review deck

**Files:**
- Create: `frontend/src/components/ReviewDeck.tsx`, `frontend/src/lib/session.ts`
- Modify: `frontend/src/components/ReviewPane.tsx` (the reviewing, ready and out_of_date stages render `CodeHeader` + `ReviewDeck`; remove the unmount drift effect at `:148-160` and `SESSION_END_MIN_JUDGMENTS`), `frontend/src/App.tsx` (`onSessionEnd` called only from "Check for drift"), `frontend/src/lib/api.ts` (`highlightHistory(codeId, hid)`)

**Interfaces:**
- Consumes: `review(...).deck` and `below_threshold` (Task 10); history (Task 9); Task 12 components.
- Produces: `session.ts` exports `sessionIds(codeId: number): Set<number>`, `addToSession(codeId: number, hid: number): void`, `clearSession(codeId: number): void` (localStorage key `tagging.session.<codeId>`).
- [ ] **Step 1:** Implement per `design.md` 5.3: one card; text scrolls in a fixed height with the hint only on overflow; chips for other codes where `final` is true (removing one judges No for that code) and "+ add code" as a `<select>` of active codes; `VerdictControl` large; Jev's score hidden until a verdict, then "Jev said 0.82 · tagged" or "Jev has no answer for this highlight"; Next (→) slides left, skips when no verdict (skipped return at the end); Back (←); keys Y / E / N / S / F ignored in editable fields and selects; pause card every 10 advanced verdicts ("Check for drift" / "Keep going"); "All N judged" end card; collapsed "Judged (N)" strip that brings a card back; verdict history on the card from `highlightHistory` when it has more than one entry, shown quietly; collapsed "Below threshold (N)" list of find-more no rows with `ClampText` and `VerdictControl`. Session count from `session.ts`; "Check for drift" calls `onSessionEnd(codeId, sessionIds(codeId).size)` then `clearSession`.
- [ ] **Step 2:** Frontend check. Expected: pass.
- [ ] **Step 3:** Browser check against prototype tab 2 on the copied database, without clicking "Check for drift" (it would draft a paid proposal): keys, skip, back, pause after 10, score reveal, null-score message, session count surviving a code switch and counting a re-judged highlight once. Say what was checked.
- [ ] **Step 4:** `git commit -am "Replace review sections with a card deck"`

### Task 16: Proposal panel in the header

**Files:**
- Modify: `frontend/src/components/ProposalPanel.tsx`, `frontend/src/lib/api.ts` (`proposalDisagreements(id)`)

**Interfaces:**
- Consumes: Task 10 rows; existing `scoreProposal`, `proposal`, `proposalOutliers`, `acceptProposal`, `dismissProposal`; `CodeHeader` children slot (Task 14).
- [ ] **Step 1:** Implement per `design.md` 5.4 and 5.5: renders inside the header; "Based on N disagreements ▾" expands rows in place (no scrolling) with `ClampText`, "You said: … · Jev 0.38" eyebrow directly above a small `VerdictControl`; parts table shows full current and proposed definitions, added words highlighted, proposed side editable; include-rule row labelled "Include rule (from N edge cases)" when it came from edge cases; "Test with Jev" filled (then "Test again"), "Accept selected" and "Dismiss" quiet; results headline percent match with the kappa tooltip copy from `design.md` 5.4; "Newly wrong (N)" / "Still wrong (N)" rows with the eyebrow (`human` at test time) and `VerdictControl`; on a Tagged code, the warning line above the buttons. Keep existing 409 messages and the proposal history with Roll back on the newest accepted proposal.
- [ ] **Step 2:** Frontend check. Expected: pass.
- [ ] **Step 3:** Browser check against prototype tab 3 using an existing proposal in the copied database (no Test with Jev click: it is a paid score). Say what was checked.
- [ ] **Step 4:** `git commit -am "Move the proposal into the header with inline disagreements"`

### Task 17: Tagged page

**Files:**
- Create: `frontend/src/components/TaggedView.tsx`
- Modify: `frontend/src/components/ReviewPane.tsx` (Tagged and Finished stages render `CodeHeader` + `TaggedView`; `BulkTaggingView` is no longer rendered), `frontend/src/lib/types.ts` (`SpotCheck = { bands: { center: number; rows: Row[] }[]; below_threshold: Row[] }`)

**Interfaces:**
- Consumes: Task 7 spot-check; `bulkCorrections`, `dismissFlag`, `markComplete`, `reopenCode`; Task 12 components.
- [ ] **Step 1:** Implement per `design.md` 5.5: corrections open in place from the header flag (one line saying looking or dismissing never forces a rerun, rows with eyebrow and `VerdictControl`, quiet "Dismiss flag"); stacked one-line checklist (each band with rows has ≥1 verdict; below threshold has ≥1 verdict; complete), never gating; bands as lists of rows (Jev score, `ClampText`, small `VerdictControl`) with a plain 18px SVG caret, vertically centred on the label, shown once the band has a verdict, manual collapse only; empty bands show "No highlights in this band"; "Below threshold · anything that should be tagged?"; link to the full above-threshold list (existing `bulkHighlights` paging); "Mark complete" passes the shown ids; Finished shows Reopen.
- [ ] **Step 2:** Frontend check. Expected: pass.
- [ ] **Step 3:** Browser check against prototype tab 4 on the copied database. Say what was checked.
- [ ] **Step 4:** `git commit -am "Add the Tagged page: banded spot-check, checklist, corrections"`

### Task 18: Getting started, removals, rename, docs

**Files:**
- Create: `frontend/src/components/GettingStarted.tsx`
- Modify: `frontend/src/App.tsx`, `frontend/src/components/SetupPanel.tsx` (behind a "Researcher setup" link), delete `frontend/src/components/BulkBar.tsx`, stop rendering `VersionsPanel`, and remove the "Run sample" button from `RunControls` (its run status line stays), `CLAUDE.md` (section 1 summary, section 2 test count, section 4 spot-check bullet, the "Drift check" pointer), `README.md` (first-use steps)

- [ ] **Step 1:** `GettingStarted` per `design.md` 5.1 and 8a: shown when the current codebook has `human_judgments == 0` and `runsOverview` has no sample run; topics with Delete (PATCH `status: "RETIRED"`) and Undo, "+ Add topic" (`api.addCode`, parent null), "Run sample (200 highlights)" (`api.startRun()`); reopenable from "Researcher setup". Remove the batch bar, the versions panel, any remaining "Done reviewing" copy. Update `CLAUDE.md`: the Drift check pointer says drafting happens only on "Check for drift" (prompted every 10 cards); §4 spot-check bullet describes bands; test count from the final run.
- [ ] **Step 2:** Backend suite and frontend check. Expected: all pass; record the new test count in `CLAUDE.md`.
- [ ] **Step 3:** Browser check of Getting started on a scratch copy with no verdicts (`TAGGING_DB_PATH` to a fresh file, then import the topic codebook through Researcher setup — no Run sample click). Say what was checked.
- [ ] **Step 4:** `git commit -am "Add Getting started, remove retired controls, update docs"`

---

## Self-review notes (for the executor)

- Every `design.md` section maps to a task: 5.1 → 18; 5.2 → 5, 8, 12, 13; 5.3 → 4, 6, 9, 10, 14, 15; 5.4 → 3, 10, 16; 5.5 → 7, 8, 14, 17; 5.6 → 14 (Ready button); 6 → 12; 7 and 8b → 1, 2, 3, 5, 6, 7, 11; 8a → 13, 14, 18.
- No task adds or changes a column. If one seems necessary, stop and ask the researcher.
