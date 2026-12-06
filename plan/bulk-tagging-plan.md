# Bulk Tagging Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

Once a researcher trusts a code, they can unlock a bulk run that asks Jev about that one code
for every unjudged highlight. Then they can spot-check the results, mark the code complete,
and keep track of corrections afterwards. The backend gets a new run kind (`"bulk"`) with
cancel and resume, one new append-only table (`code_completion`), and three small services
(unlock, bulk state, completion). The frontend gets a bulk panel in the review header, a Bulk
view, and code-list badges. The researcher sees "3 of 5 judged since your last refinement"
turn into a "Tag all highlights" button, a progress bar, and then totals with an optional
spot-check and a "Mark complete" button.

**Goal:** Build the "Bulk tagging" section of `plan/design.md` end to end.

**Architecture:** Unlock, staleness and corrections are computed on read from existing rows
(`coding`, `code_revision`, `code_rules`, `drift_proposal`) plus the new `code_completion`
table. Nothing needs a new column. The bulk run reuses `_Judging` with `only_code_ids=[code]`,
as the sample rerun does. It keeps cancel state in memory, and resumes by reusing the same
`search_run` row.

**Tech Stack:** FastAPI, SQLAlchemy, SQLite, pytest with `FakeJev`; React 19, Vite, TypeScript.

**Spec:** `plan/design.md`, section "Bulk tagging (settled with the user on 2026-12-01, not
built)". Terms are in `GLOSSARY.md` under "Bulk tagging".

**Where to work:** a git worktree on a new branch cut from `bulk-tagging-design`. Symlink
`../acp_pipeline_snapshot.db` and `frontend/node_modules`, and use the main checkout's
`backend/.venv/bin/python` (CLAUDE.md, "In a git worktree" in the parent repo applies the
same way here).

## Global Constraints

- No new or changed column on an existing table. The only schema change is the new table `code_completion`.
- `code_completion` rows are never deleted. The newest row per code wins.
- New config section in `backend/config.yaml`, read through a new `BulkConfig` in `app/config.py`:
  `bulk: {judgments_after_refinement: 5, clean_streak: 5, agreement_warn_below: 0.75, spot_check_above: 10, spot_check_below: 10, spot_check_band: 0.15, correction_warn_at: 3, page_size: 50}`.
  Services never hard-code these.
- Facilitator turns (`marks.facilitator_ids`) are excluded from the unlock counts, the bulk pool, totals, `review_counts`, corrections and the spot-check.
- A refinement is `code_revision` with `field in ("name", "definition")`, or a `drift_proposal` with status `accepted | dismissed | rolled_back` (its `decided_at`). A `no_change` proposal is not one.
- A change, which makes bulk results stale and reopens a complete code, is `code_revision` with `field in ("name", "definition")`, or any `code_rules` row. A threshold change is neither.
- The bulk run writes ordinary AI `coding` rows (`status="suggested"`, `run_id`, `ai_metadata` with `model`, `run_id`, `question_instructions_hash`). There is no cost confirm.
- One Jev job at a time: start and resume go through `search_run._start_lock` and `check_no_jev_job`.
- The run status spelling is `"done"`. The new value `"cancelled"` must also be added to `RunState` in `frontend/src/lib/types.ts`, and `"bulk"` to `RunKind`.
- UI copy, verbatim:
  - "Bulk tagging: {n} of {needed} judged since your last refinement"
  - "Tag all highlights"
  - "Bulk tagging interrupted: {answered}/{total} highlights reviewed"
  - "every highlight already has a Jev call"
  - "⚑ {n} corrections since bulk run"
  - "Complete"
- `BulkBar.tsx` already means multi-select judging. New frontend files use the prefix `BulkTagging`, not `Bulk`.
- Python modules start with `from __future__ import annotations`. Tests never call the network.

## Review Focus

- **A verdict on a highlight Jev never answered**, for example one added with "Apply another code". For the clean streak it neither counts nor breaks the streak, because there is no call to match. Test in Task 1.
- **The server stops mid-run.** `fail_orphaned_runs` marks the run failed, the code shows "interrupted", and Resume asks only about the unanswered highlights. Test in Task 2.
- **Highlights judged between cancel and resume** are skipped on resume, because a verdict wins anyway. Test in Task 2.
- **The review with thousands of bulk positives.** `review()`'s `found` "extra" list must not pull in every bulk final-yes highlight, because they belong to the Bulk view. Test in Task 3.
- **A threshold change after a bulk run** doesn't make it stale. Totals, `review_counts` and corrections are recomputed at the new threshold. Test in Task 3.

---

### Task 1: Config, `code_completion` table, and unlock rules

**Files:**
- Modify: `backend/config.yaml`, `backend/app/config.py` (add `BulkConfig`, field `bulk` on `Config`)
- Modify: `backend/app/models.py` (add `CodeCompletion`)
- Create: `backend/app/services/bulk_unlock.py`
- Test: `backend/tests/test_bulk_unlock.py`

**Interfaces:**
- Produces:
  - `CodeCompletion` with table `code_completion` and columns `id, code_id (FK code), action (str: "completed" | "reopened" | "flag_dismissed"), note (str | None), spot_check (JSON | None), bulk_run_id (FK search_run | None), created_by, created_at`.
  - `bulk_unlock.last_refinement_at(db: Session, code_id: int) -> datetime | None`
  - `bulk_unlock.last_change_at(db: Session, code_id: int) -> datetime | None`
  - `bulk_unlock.unlock_status(db: Session, code_id: int) -> dict`, which returns:
    - `unlocked: bool`
    - `path: "refinement" | "clean_streak" | None`
    - `judged_since_refinement: int` and `needed: int`
    - `streak: int` and `streak_needed: int`
    - `agreement: dict` (the `judgments.agreement_stats` keys, over judgments after the refinement)
    - `agreement_warning: bool`

- [ ] **Step 1: Write the failing tests** in `test_bulk_unlock.py`, seeding rows directly with `TaggingSession` (copy the `codes`, `db` and `_ai` helpers from `tests/test_judgments.py`):
  - `test_locked_without_refinement_or_streak`: with 4 matching verdicts, `unlocked is False`.
  - `test_refinement_then_five_judgments_unlocks`: a definition `CodeRevision`, then 5 verdicts (2 of them disagreeing), gives `unlocked`, `path == "refinement"` and `judged_since_refinement == 5`.
  - `test_judgments_before_refinement_do_not_count`: 5 verdicts, then a revision, gives `judged_since_refinement == 0`.
  - `test_dismissed_and_rolled_back_proposals_are_refinements` and `test_no_change_proposal_is_not_a_refinement`.
  - `test_threshold_revision_is_not_a_refinement`.
  - `test_star_counts_as_a_judgment` (`judgments.star`).
  - `test_facilitator_turn_does_not_count`.
  - `test_clean_streak_of_five_unlocks`: 5 verdicts that match AI calls at threshold, both yes and no, give `path == "clean_streak"`.
  - `test_disagreement_restarts_streak`: match, match, disagree, match, match, match gives `streak == 3`.
  - `test_streak_skips_highlights_without_an_ai_call` (Review Focus).
  - `test_streak_counts_only_after_last_change`: 5 matches, then a `CodeRules` row, gives `streak == 0`.
  - `test_agreement_warning_below_config`: 5 verdicts after a refinement with 3 matches gives `agreement_warning is True`.
- [ ] **Step 2: Run** `cd backend && .venv/bin/python -m pytest tests/test_bulk_unlock.py -q`. Expected: fails on the import of `bulk_unlock`.
- [ ] **Step 3: Implement** the config, model and service.
  - "Judged after X" compares the human `coding.created_at` with X. A highlight counts once, at its newest human row.
  - The streak walks distinct highlights by newest human row id, newest first, and stops at the first mismatch. Each one compares the human verdict with `Latest.ai_probability >= code.threshold`. A highlight with no AI row is skipped.
  - With no change at all, every judgment counts toward the streak.
- [ ] **Step 4: Run** the same command, then the full suite. Expected: all pass, 252 + the new tests.
- [ ] **Step 5: Commit** with the message "Add bulk tagging config, code_completion table and unlock rules".

### Task 2: The bulk run, with cancel and resume

**Files:**
- Modify: `backend/app/services/search_run.py`, `backend/app/routers/runs.py`, `backend/app/schemas.py`
- Test: `backend/tests/test_bulk_run.py` (reuse `FakeJev` and fixtures by importing them from `tests/test_search_run.py`)

**Interfaces:**
- Consumes: `bulk_unlock.unlock_status` and `bulk_unlock.last_change_at` (Task 1).
- Produces:
  - `search_run.BULK = "bulk"`. `create_run(db_t, scope_code_id, rescore_of=None, bulk: bool = False) -> int`. A bulk run stores `scope_code_id=None` and `summary={"kind": "bulk", "code_id": code}`.
  - `def _bulk(db_c, db_t, run_id: int, code: int, client) -> None`. Dispatched from `run_search` when `summary.kind == "bulk"`. Its summary is `{"kind": "bulk", "code_id", "total", "answered", "positives", **_counts}`. `total` is the answered count plus the pool size, recomputed on resume.
  - `start_bulk(code_id: int) -> int`: 409 `RunConflict` unless the code is active and `unlock_status(...)["unlocked"]`, or when a current bulk run exists. It refuses while any Jev job runs.
  - `cancel(run_id: int) -> None`: sets a `threading.Event` in `_cancel: dict[int, threading.Event]`. The loop checks it between batches, then sets `status="cancelled"`, `finished_at`, and `save()`.
  - `resume_bulk(run_id: int) -> None`: 409 unless the run's kind is bulk, its status is `cancelled` or `failed`, and `last_change_at(code) <= run.started_at`. It sets `status="running"`, clears `finished_at` and the summary's `error`, and restarts the thread on the same row.
  - `current_bulk_run(db_t, code_id) -> SearchRun | None`: the newest bulk run for the code whose `started_at >= last_change_at` (any status).
  - Routes:
    - `POST /runs` with `RunRequest.bulk: bool = False` (needs `code_id`), returning 202 `{run_id}`.
    - `POST /runs/{id}/cancel` returns 202.
    - `POST /runs/{id}/resume` returns 202.
    - `_check_can_start` for find-more on a code with a current, done bulk run returns 409 with detail "every highlight already has a Jev call".

- [ ] **Step 1: Write the failing tests:**
  - `test_bulk_asks_one_code_per_request`: every `body["questions"]` equals `{f"c{a}"}`.
  - `test_bulk_skips_facilitator_and_human_judged`: the asked highlight ids are all non-facilitator ids minus the judged ones, and `summary["total"]` equals that count.
  - `test_bulk_writes_suggested_ai_rows`: every row has `status == "suggested"` and `run_id == run.id`.
  - `test_bulk_is_not_a_current_sample`: `judgments.current_samples` doesn't list it.
  - `test_start_bulk_locked_returns_409` and `test_start_bulk_while_run_running_returns_409`.
  - `test_cancel_stops_between_batches`: `FakeJev(on_call=...)` calls `cancel` after the first batch. The status is `"cancelled"` and `answered < total`.
  - `test_resume_asks_only_unanswered`: no highlight is asked twice across both passes, and the same `run.id` ends `"done"`.
  - `test_resume_skips_highlights_judged_since_cancel` (Review Focus).
  - `test_resume_after_orphaned_restart` (Review Focus): call `fail_orphaned_runs`, then resume.
  - `test_resume_refused_after_definition_change` returns 409.
  - `test_find_more_refused_while_bulk_current`.
  - `test_post_bulk_in_background`: through `TestClient`, with `HttpJevClient` monkeypatched as in `test_post_rescore_in_background`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_bulk_run.py -q`. Expected: fails.
- [ ] **Step 3: Implement.**
  - The pool is `j.all_ids` minus `j.human_judged[code]` minus the highlight ids of AI rows that already have this `run_id`.
  - Batches go through `j.judge_batch` in chunks of `search.jev_concurrency`, as `_rescore_sample` does.
- [ ] **Step 4: Run** the new file, then the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message "Add the bulk run with cancel and resume".

### Task 3: Bulk state, review counts and corrections

**Files:**
- Create: `backend/app/services/bulk_state.py`, `backend/app/routers/bulk.py` (registered in `app/main.py`)
- Modify: `backend/app/services/judgments.py` (`review`: leave bulk-only highlights out of `found`)
- Test: `backend/tests/test_bulk_state.py`

**Interfaces:**
- Consumes: Task 1 and Task 2 (`current_bulk_run`, `unlock_status`, `CodeCompletion`).
- Produces:
  - `bulk_state.state(db_t, code_id) -> dict` with:
    - `state: "locked" | "ready" | "running" | "done" | "interrupted" | "stale"`
    - `unlock`
    - `run` (`_serialize_run` or None)
    - `totals: {above, below, unanswered}`
    - `review_counts`
    - `corrections: {count, highlight_ids, warn}`
    - `complete: bool`
  - `stale` means the newest bulk run has `started_at < last_change_at`. While stale, `unlock` is recomputed as usual.
  - `bulk_state.review_counts(db_t, code_id) -> dict` with `human_applied, human_not_applied, ai_applied, ai_not_applied, unanswered, corrections_since_bulk`, over all non-facilitator highlights.
  - `bulk_state.corrections(db_t, code_id) -> list[int]`:
    - It looks at highlights whose newest human row is after the baseline: the latest of the current bulk run's `finished_at`, the newest `completed` row, and the newest `flag_dismissed` row.
    - A highlight counts when its verdict differs from its newest AI row at or before that human row, read at the current threshold.
    - It returns an empty list when there is no current bulk run.
  - `bulk_state.overview(db_t) -> dict[str, {state, corrections, warn, complete}]` for every active code.
  - Routes:
    - `GET /codes/{id}/bulk` returns `state`.
    - `GET /bulk/overview`.
    - `GET /codes/{id}/bulk/highlights?page=0` returns `{total, page, page_size, rows}`. The rows are above-threshold highlights from the current bulk run with no human verdict, in descending probability, shaped like `review()` rows.
- [ ] **Step 1: Write the failing tests:**
  - `test_state_progression`: locked, then ready, then done, then stale after a `code_rules` row.
  - `test_interrupted_when_cancelled`.
  - `test_totals_split_at_threshold`.
  - `test_review_counts_buckets`.
  - `test_threshold_change_recomputes_not_stale` (Review Focus).
  - `test_correction_from_other_code_view`: `judgments.judge(..., applied=False)` on a bulk-yes highlight counts 1.
  - `test_correction_missed_highlight`: an applied verdict on a bulk-no highlight counts.
  - `test_agreeing_verdict_is_not_a_correction`.
  - `test_flag_dismissed_resets_count`.
  - `test_warn_at_config`.
  - `test_review_found_excludes_bulk_only_highlights` (Review Focus).
  - `test_bulk_highlights_paged`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_bulk_state.py -q`. Expected: fails.
- [ ] **Step 3: Implement.** In `review()`, the "extra" final-yes list (judgments.py:291-295) only includes highlights that have a human row or an AI row from a non-bulk run.
- [ ] **Step 4: Run** the new file and the full suite. Expected: all pass, including the existing review tests.
- [ ] **Step 5: Commit** with the message "Add bulk state, review counts and corrections".

### Task 4: Complete, reopen, flag dismissal and the spot-check

**Files:**
- Create: `backend/app/services/completion.py`; routes added to `backend/app/routers/bulk.py`
- Modify:
  - `backend/app/services/codebook_edit.py` (`edit_code`)
  - `backend/app/services/rules.py` (`set_rules`)
  - `backend/app/services/versions.py` (restore, after its `CodeRules` and revision writes)
  - `backend/app/services/search_run.py` (`_Judging`, to leave out complete codes)
- Test: `backend/tests/test_completion.py`

**Interfaces:**
- Consumes: `bulk_state.state` and `current_bulk_run`.
- Produces:
  - `completion.is_complete(db, code_id) -> bool`: true when the newest row's action is `completed`, skipping `flag_dismissed` rows.
  - `completion.complete_code_ids(db) -> set[int]`.
  - `completion.mark_complete(db, code_id, note: str | None, spot_check_ids: list[int]) -> CodeCompletion`.
    - It returns 409 unless the state is `"done"`.
    - `spot_check` is `{"shown": len(ids), "judged": n, "agreed": m}`, where `agreed` counts the ids whose verdict matches the bulk call. It is None when no ids are given.
  - `completion.reopen(db, code_id) -> CodeCompletion` returns 409 if the code isn't complete.
  - `completion.reopen_after_change(db, code_id) -> None` writes a `reopened` row only if the code is complete.
  - `completion.dismiss_flag(db, code_id) -> CodeCompletion`.
  - `bulk_state.spot_check(db_t, code_id, rng) -> {above: rows, below: rows}`:
    - `above` is up to `spot_check_above` random unjudged highlights at or above the threshold.
    - `below` is up to `spot_check_below` random unjudged highlights at or above `threshold - spot_check_band` and below the threshold.
    - Both come from the current bulk run.
  - `_Judging`: when `only_code_ids` is None, it leaves out `complete_code_ids`, except the find-more scope code.
  - Routes:
    - `GET /codes/{id}/bulk/spot_check`
    - `POST /codes/{id}/complete` with body `{note?: str, spot_check_ids?: list[int]}`
    - `POST /codes/{id}/reopen`
    - `POST /codes/{id}/flag/dismiss`
    - Requests use Pydantic models in `schemas.py`.
- [ ] **Step 1: Write the failing tests:**
  - `test_mark_complete_requires_done_bulk_run`.
  - `test_mark_complete_records_spot_check`.
  - `test_mark_complete_without_spot_check`.
  - `test_reopen_writes_row`.
  - `test_definition_edit_reopens`: through `edit_code`.
  - `test_proposal_rules_change_reopens`: through `rules.set_rules`.
  - `test_version_restore_reopens`.
  - `test_threshold_edit_does_not_reopen`.
  - `test_spot_check_band_and_sizes`.
  - `test_spot_check_excludes_judged_and_facilitator`.
  - `test_sample_run_skips_complete_codes`: `FakeJev` bodies have no `c{complete}` key.
  - `test_find_more_skips_other_complete_codes`.
  - `test_rows_never_deleted`: the `code_completion` count only grows.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_completion.py -q`. Expected: fails.
- [ ] **Step 3: Implement.** Call `reopen_after_change` in `edit_code` only when name or definition changed.
- [ ] **Step 4: Run** the new file and the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message "Add marking codes complete, reopening, flag dismissal and spot-check".

### Task 5: Export additions

**Files:**
- Modify: `backend/app/services/export.py`
- Test: `backend/tests/test_export.py` (add tests)

**Interfaces:**
- Consumes: `bulk_state.review_counts`, `current_bulk_run`, `completion`.
- Produces:
  - In `codings[]`, the row that carries `final` gets `final_source: "human" | "ai"`. Other rows get `final_source: None`.
  - `x_tagging.codes[str(id)]` gains:
    - `bulk`: `{run_id, started_at, finished_at, status, stale, answered, failed}`, or None.
    - `completed`: `{at, note, spot_check}`, or None.
    - `review_counts`.
- [ ] **Step 1: Write the failing tests:**
  - `test_final_source_human_and_ai`.
  - `test_export_bulk_block`, including `stale` after a definition change.
  - `test_export_completed_block`, which is None after a reopen.
  - `test_export_review_counts_match_bulk_state`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_export.py -q`. Expected: the new tests fail.
- [ ] **Step 3: Implement** in `final_by_row` (export.py:44-47) and the per-code dict (142-159).
- [ ] **Step 4: Run** the full suite. Expected: all pass.
- [ ] **Step 5: Commit** with the message "Export final_source, bulk, completed and review counts".

### Task 6: Frontend types, API and the bulk panel in the review header

**Files:**
- Modify: `frontend/src/lib/types.ts`, `frontend/src/lib/api.ts`, `frontend/src/components/RunControls.tsx`, `frontend/src/components/ReviewPane.tsx`, `frontend/src/App.tsx`
- Create: `frontend/src/components/BulkTaggingPanel.tsx`

**Interfaces:**
- Consumes: the Task 2–4 routes.
- Produces:
  - Types: `RunState` gains `"cancelled"`, and `RunKind` gains `"bulk"`. New types mirroring the backend dicts: `BulkUnlock`, `BulkState`, `BulkOverview`, `BulkHighlightsPage`, `SpotCheck`.
  - API methods:
    - `api.startBulk(codeId)`, `api.cancelRun(runId)`, `api.resumeRun(runId)`
    - `api.bulkState(codeId)`, `api.bulkOverview()`, `api.bulkHighlights(codeId, page)`, `api.spotCheck(codeId)`
    - `api.markComplete(codeId, note, spotCheckIds)`, `api.reopenCode(codeId)`, `api.dismissFlag(codeId)`
  - `<BulkTaggingPanel codeId state run anyRunning onStart onCancel onResume />`, rendered inside `.review-header`:
    - **Locked:** "Bulk tagging: {n} of {needed} judged since your last refinement". With no refinement, it shows the streak count instead ("{streak} of {streak_needed} in a row agree with Jev").
    - **Ready:** the "Tag all highlights" button, with agreement "{matches} of {n} match", plus a warning when `agreement_warning`.
    - **Running:** a progress bar (`answered/total`) and Cancel.
    - **Interrupted:** "Bulk tagging interrupted: {answered}/{total} highlights reviewed", and Resume.
    - **Stale:** a note that the definition changed, plus the locked progress.
  - `useRun` polling covers bulk runs unchanged, because they're `SearchRun`s.
  - `RunControls.describe` labels a bulk run "Bulk tagging {code name}".
  - "Find more" is disabled with the title "every highlight already has a Jev call" while the state is done.
- [ ] **Step 1: Implement the types and API**, then run `cd frontend && npx tsc -b --noEmit`. Expected: exit 0.
- [ ] **Step 2: Implement the panel and wiring.** `App.tsx` reloads `bulkOverview` in `runsFinished`.
- [ ] **Step 3: Run** `npx tsc -b --noEmit && npm run lint && npm run build`. Expected: all exit 0 with no lint warnings.
- [ ] **Step 4: Check by hand** against a scratch database (`TAGGING_DB_PATH=<scratch copy>`), with backend on 8010 and frontend on 5176. Open a code with no judgments and see the locked text. Seed 5 matching verdicts and see the button. No live Jev run without the user's go-ahead.
- [ ] **Step 5: Commit** with the message "Add the bulk tagging panel to the review header".

### Task 7: Bulk view, completion and code-list badges

**Files:**
- Create: `frontend/src/components/BulkTaggingView.tsx`
- Modify: `frontend/src/components/ReviewPane.tsx`, `frontend/src/components/CodeList.tsx`, `frontend/src/App.tsx`

**Interfaces:**
- Consumes: the Task 6 types and API.
- Produces:
  - `<BulkTaggingView>` shown in `ReviewPane` when the state is `done`, `interrupted` or `stale`, above the existing sections. It has:
    - totals, and the `review_counts` line;
    - a "Spot-check" button that loads `api.spotCheck` and renders the rows with the existing `RowList` ✓/✗/☆ controls;
    - a paged "Above threshold" list;
    - "Mark complete" with an optional note, which sends the spot-check ids shown;
    - "Reopen" when complete.
  - The flag: "⚑ {n} corrections since bulk run" in the review header and on the code row, in a warning style when `warn`. Clicking it filters the review to `corrections.highlight_ids`. A "Dismiss" button calls `api.dismissFlag`.
  - `CodeList`:
    - a state badge (locked, ready, running, done, interrupted, stale) and a "Complete" badge;
    - complete codes sorted to the bottom within their sibling group;
    - a "Hide complete" toggle, kept in `localStorage` behind try/catch.
- [ ] **Step 1: Implement**, then run `npx tsc -b --noEmit && npm run lint && npm run build`. Expected: all exit 0.
- [ ] **Step 2: Check by hand** on the scratch database, with rows seeded as a finished bulk run (an AI `coding` row with that `run_id` and a `search_run` whose `summary.kind == "bulk"`):
  - spot-check, then mark complete; the code moves to the bottom with "Complete";
  - × that code's chip from another code's review; the flag shows 1;
  - Dismiss clears it;
  - a definition edit shows "stale" and reopens the code.
- [ ] **Step 3: Commit** with the message "Add the bulk tagging view, completion and code-list badges".

### Task 8: Docs

**Files:**
- Modify: `CLAUDE.md`, `plan/design.md`, `README.md`

- [ ] **Step 1:** In `CLAUDE.md`:
  - add `code_completion` to the never-deleted rule;
  - add a row to the paid-calls table for `POST /runs` with `bulk: true` (one request per unjudged, non-facilitator highlight, one code each, about 1,400 input tokens; ask before a live run);
  - add `bulk` to the config list in the rules table;
  - note that the run status gains `"cancelled"`;
  - update the test count to the number the full suite reports.
- [ ] **Step 2:** In `plan/design.md`, change the section title from "not built" to the build date, and update milestone 3. In `README.md`, add one usage paragraph.
- [ ] **Step 3: Run** the full backend suite and the frontend typecheck, lint and build, and record the counts. Commit with the message "Document bulk tagging".
