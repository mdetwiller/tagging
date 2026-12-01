# CLAUDE.md

Rules and pointers for working in this repo. Update CLAUDE.md in the same commit as any
change to the behaviour it describes, because a stale rule here misleads every later session.

## 1. What this project is

The Tagging prototype is Codestormer's Phase 3, built as its own single-user, local-only app.
It imports Codestormer's reconciled codebook, ranks Cortico highlights against each code by
embedding similarity (OpenAI `text-embedding-3-small`), asks Jev (TypeSafe) for a Noul
probability per code, and lets the researcher accept, reject and apply codes in bulk, with
per-code agreement and a JSON export. The stack is FastAPI + SQLAlchemy (`backend/`) and
React 19 + Vite + TypeScript (`frontend/`). Source data is `../acp_pipeline_snapshot.db`
(read-only); everything the app writes goes to `db/tagging.db` and `data/embeddings/`.
Milestones 1 and 2 (drift proposals), highlight marks (facilitator turns, stars) and codebook versions are merged to `main`. The topic codebook pipeline (`scripts/suggest_topics.py`, `services/topics.py`) suggests a flat topic codebook (what people talk about) that a thematic codebook is later derived from.

## 2. Development commands

| Purpose | Command |
|---|---|
| Setup (backend) | `cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` |
| Setup (frontend) | `cd frontend && npm install` |
| Run backend | `cd backend && .venv/bin/uvicorn app.main:app --port 8010` (no `--reload`; `GET /health` returns `{"ok":true}`) |
| Stop backend | `lsof -ti tcp:8010 -sTCP:LISTEN \| xargs kill` (stop by port, because `--reload` workers orphan and don't show as uvicorn; `-sTCP:LISTEN` matters, because without it the Claude app's browser connection to the backend is listed too and gets killed) |
| Run frontend | `cd frontend && npm run dev`, then open http://localhost:5176 |
| Test | `cd backend && .venv/bin/python -m pytest -q` (337 tests, about 21 s) |
| Typecheck | `cd frontend && npx tsc -b --noEmit` |
| Lint | `cd frontend && npm run lint` (oxlint; exits 0 with no warnings) |
| Build | `cd frontend && npm run build` |
| Backfill test calls | `cd backend && .venv/bin/python scripts/backfill_test_calls.py <proposal id> --dry-run` (then without `--dry-run`): for a proposal accepted before accepts wrote its Jev test's answers as AI calls. Writes `coding` rows to `db/tagging.db`, so the user runs the real pass. |

- **Ports are fixed:** backend 8010, frontend 5176 (`strictPort`), because CORS allows only `http://localhost:5176` and `frontend/src/lib/api.ts` hard-codes `BASE = "http://localhost:8010"`.
- **Never use ports 8000/5173** (Notes in the Margin) **or 5174/5175** (Codestormer), because those apps run beside this one and hold the user's data.
- **Tests never call the network** and need no real keys. Jev and OpenAI are faked. They do read the real snapshot, read-only.
- **The tests' databases:** `tests/conftest.py` sets `TAGGING_DB_PATH`, `TAGGING_EMBEDDINGS_DIR` and `TAGGING_TOPICS_DIR` to temp paths with `setdefault`. Never export any of them in your shell pointing at the real `db/tagging.db`, `data/embeddings/` or `data/topics/`, because tests would write into them.
- **Gaps:** there is no backend lint or typecheck and no frontend tests.

## 3. Rules

| Rule | Reason |
|---|---|
| Never write to `../acp_pipeline_snapshot.db`. It is opened only as `sqlite:///file:<path>?mode=ro&immutable=1&uri=true` with `PRAGMA query_only = ON`; never `add()` or `commit()` through the Cortico session. | It is the source data, shared with Notes in the Margin. |
| Snapshot path comes from `cortico_db_path` in `backend/config.yaml`; the tagging DB from `TAGGING_DB_PATH`, default `db/tagging.db`. | One place to repoint both. |
| Rows in `coding`, `code`, `code_revision`, `highlight_status`, `family_note`, `code_rules`, `drift_proposal`, `proposal_score`, `highlight_mark`, `codebook_version` and `code_completion` are never deleted. Retiring, rejecting and removing are new rows or status changes; a family note's current text, a code's current include/exclude rules, and a highlight's current star or facilitator mark, are its newest row. | Judgments and codebook edits must stay auditable. |
| Rename, move, definition edit, threshold edit and retire each write a `code_revision` row first; so do adding a code (field `created`) and each field a version restore changes (`services/versions.py`). | The revision history goes into the export. |
| Every AI row has `is_ai_generated=True`, `status="suggested"`, and `ai_metadata` with at least `model`, `run_id`, `question_instructions_hash`. The rows an accepted proposal's Jev test writes have `run_id` null and carry `proposal_id` instead. | Only the user files judgments, and every AI row must be traceable to its run (or proposal) and prompt. |
| Single user: `config.user_id = 101` is used for `created_by`. | There is no auth. |
| Thresholds (default 0.5), search settings (`max_tries_per_code`, `target_positives`, `hard_to_find_below`, `random_share`, `jev_concurrency`, `sample_size`) and the star cap (`jev.max_starred_examples`, 5) and drift settings (`model`, `reasoning_effort`, `daily_token_cap`, `max_judged_examples`, `timeout_seconds`, `min_disagreements_for_threshold`, `redraft_after_judgments`) and bulk settings (`bulk.*`: unlock counts, agreement warning, spot-check, corrections, page size) live in `backend/config.yaml`; never hard-code them in services. | The user tunes them without code changes. |
| Jev: `POST https://api.typesafe.ai/v1/systemone`, model `jev-latest`, `Authorization: Bearer $TYPESAFE_API_KEY`, 5 attempts with backoff from 2 s on 429/500/502/503/504 and network errors. No cost warning. | Copied from Codestormer's `call_jev`; the user chose no warning. |
| Jev's answer is read from `{"c<code_id>": {"type": "noul", "noul": <0..1>}}`. A missing answer is counted in `missing_answers`, never saved as a null probability. | Found in the live probe of 2026-11-13. |
| A facilitator turn (`marks.facilitator_ids`) is left out of every review section, sample and find-more pool, agreement, drift disagreements and judged examples, proposal scoring and Jev's human examples. A new read of judgments for any of those must filter it too. Starred highlights (`marks.starred_ids`) are pinned "fits" examples in `search_run.code_instructions`. | A facilitator's words are not data for any code. |
| Python modules start with `from __future__ import annotations`. | House style. |
| A new or changed column on an existing table: stop and ask the user how to migrate. | There are no migrations; `create_all` only adds missing tables, and `db/tagging.db` holds real judgments. |

## 4. Paid and external calls

| Call | What it costs | Rule |
|---|---|---|
| `POST /embeddings` (OpenAI) | First run about 1.02M tokens, about $0.02; later runs only stale code queries and new highlights | Requires `{"confirm": true}` after the estimate from `GET /embeddings/status` (otherwise 400). Ask the user before triggering it. |
| `POST /runs` (Jev) | One request per highlight, each asking about every active code (about 4.4k input tokens with 57 codes). With no `code_id` it is a sample run: `search.sample_size` (200) random highlights, about 0.9M input tokens. With `code_id` it is a find-more run for that code: up to 200 requests (one took 168 requests and 736,054 tokens). With `code_id` and `rescore_sample: true` it is a sample rerun (the review's "Rerun sample for this code"): one request per highlight of the code's current sample, each asking about that code only. With `code_id` and `bulk: true` it is a bulk run: one request per highlight that is not a facilitator turn and has no human verdict for the code, each asking about that code only (about 1,400 input tokens each, up to about 4,800 requests, about 6.8M input tokens for the whole corpus). No TypeSafe price is recorded. | Ask the user before starting a live run, a bulk run above all, and before resuming one (`POST /runs/{id}/resume`). |
| `POST /codes/{id}/drift` (OpenAI) | One `drift.model` call per proposal, drafted only when the code has a disagreement, no open `suggested` proposal, and no `no_change` answer waiting for `drift.redraft_after_judgments` new verdicts. The model names one change type (narrow, widen, reframe, threshold only, no change) and `_validate` drops every field the type doesn't allow (`CHANGE_FIELDS`), any threshold below `drift.min_disagreements_for_threshold` disagreements, and rules past `PROPOSAL_MAX_RULES` (2). Refused with 409 when today's (local day) proposal tokens plus the estimate (prompt chars / 4 + 1,000) exceed `drift.daily_token_cap`. | Ask the user before triggering a live draft. Tests use a fake client; never construct `OpenAIDriftClient` in a test. |
| `POST /proposals/{id}/score` (Jev, "Test with Jev") | One request per highlight whose latest human judgment for the proposal's code is applied or not_applied, each with two questions (`cur`, `new`), or only `cur` when the proposal changes just the threshold. Writes `proposal_score` rows, never `coding`; accepting the proposal exactly as tested later copies the test's answers into `coding` (`drift._write_test_calls`), and a rollback writes the current-question answers back. Only a `suggested` proposal of an active code (409 otherwise). | Ask the user before starting a live score. |
| `scripts/suggest_topics.py` (OpenAI) | A read pass of `topics.batch_size` highlights per `topics.read_model` call (122 calls, about 1.55M input tokens for all 4,847 highlights), then one or more `topics.merge_model` calls. Read-pass labels are cached in `data/topics/read_cache/<prompt hash>.jsonl`, so a re-run with the same questions and settings only repeats the merge. `--dry-run` and `--write-questions` make no calls; `--probe` makes one tiny call per model. | Ask the user before `--probe` or a live run. Tests use `FakeClient`; never construct `OpenAITopicsClient` in a test. |

- Renaming a code or editing its definition marks its query stale; a find-more run for it returns 409 until it is re-embedded. A sample run needs no embeddings.
- A run's kind is `summary["kind"]` (`"sample"`, `"find_more"` or `"bulk"`), written when the row is created; a sample run is one whose kind is `"sample"` (it has no scope code). Older all-codes runs (no scope code, no kind) are not samples; their `run_highlight` rows count as find-more rows. A code's current sample is the newest sample run that is not running and has at least one answered highlight for that code; the review and the code list both use it, and a running sample shows only in the run status. (`judgments.current_samples`). Sample runs write no `run_highlight` rows: their highlights are the AI `coding` rows with that `run_id`. Both kinds share `_Judging` in `services/search_run.py`; keep the request, failure and write rules there.
- A sample rerun is a sample run for one code: no scope code, kind `"sample"`, and `summary` carries `code_id` and `rescore_of` (the sample run whose highlights it reuses, less facilitator turns). Its `codes` lists only that code, so it becomes that code's current sample and no other code's. It writes only AI rows; verdicts are untouched. `run_search` dispatches on `rescore_of`, and the running-run check (409) applies.
- A bulk run has no scope code, kind `"bulk"`, and `summary` carries `code_id`, `total` (answered plus what is left, recomputed on resume), `answered` and `positives`. It is never a current sample and never a find-more run. `search_run.start_bulk` refuses (409) unless the code is active and `bulk_unlock.unlock_status` says unlocked, and while the code has a current bulk run in any status (`current_bulk_run`: started at or after `bulk_unlock.last_change_at`); an interrupted run is resumed, not restarted. A find-more run for a code whose current bulk run is done returns 409 ("every highlight already has a Jev call").
- Run statuses are `running`, `done`, `failed` and `cancelled`. `POST /runs/{id}/cancel` sets the bulk run's event in `search_run._cancel`; the loop stops between batches and sets `cancelled` (409 when the run is not a running bulk run, 404 when unknown). `POST /runs/{id}/resume` restarts a `cancelled` or `failed` bulk run, or a `done` one whose `answered` is below its `total` (failed requests or missing answers), on the same row, keeping its AI rows and asking only highlights with no AI row from that run and no human verdict (including verdicts made since); `positives` is recounted from the run's rows at the code's current threshold; it is refused (409) when the code's name, definition or rules changed after the run started. A run that startup marked failed resumes too. AI rows with no `run_id` (from accepted proposals) don't count as the bulk run's answers.
- Bulk state (`services/bulk_state.py`, `routers/bulk.py`): `GET /codes/{id}/bulk` returns the state (`locked`, `ready`, `running`, `done`, `interrupted` for a cancelled, failed or done-with-gaps current run, `stale` when the newest bulk run started before the last change), unlock, the current run (the newest one while stale, so its totals show as out of date), totals at the current threshold leaving out facilitator turns, review counts and corrections; `GET /bulk/overview` gives every active code's state, corrections, warn and complete from one verdict query; `GET /codes/{id}/bulk/highlights?page=` pages the current run's above-threshold highlights with no verdict as review rows (`judgments.row_builder`). `GET /codes/{id}/bulk/corrections` gives the corrections as review rows, newest verdict first (`bulk_state.bulk_corrections`). A correction is a verdict newer than the latest of the run finishing, a `completed` row and a `flag_dismissed` row that overturns the newest AI call written before it; it needs a done current run. The review's found section leaves out final-yes highlights whose only rows for the code come from bulk runs.
- Complete (`services/completion.py`, the only definition of complete): a code is complete when its newest `code_completion` row that isn't `flag_dismissed` is `completed`; `code.status` stays `ACTIVE`. `POST /codes/{id}/complete` (`{note?, spot_check_ids?}`) needs bulk state `done` (409 otherwise, or when already complete) and records the current run's id and the spot-check `{shown, judged, agreed}`, where `agreed` compares each newest verdict with the bulk run's own call at the current threshold. `POST /codes/{id}/reopen` (409 unless complete) and `POST /codes/{id}/flag/dismiss` (409 without a done current bulk run) append rows. `GET /codes/{id}/bulk/spot_check` draws random unjudged, non-facilitator highlights from the current bulk run: up to `bulk.spot_check_above` at or above the threshold and up to `bulk.spot_check_below` within `bulk.spot_check_band` below it.
- A name, definition or rules change reopens a complete code (a `reopened` row, in the caller's transaction via `completion.reopen_after_change`): `codebook_edit.edit_code` when the name or definition actually changes (not threshold, status or parent), `rules.set_rules` always, and a version restore once per code whose name, definition or rules it changes. A new write path for those fields must call it too.
- Complete codes are left out of all-codes Jev requests (sample runs and the other codes of a find-more run; `_Judging` skips `completion.complete_code_ids` when `only_code_ids` is None). A find-more run still asks about its own scope code; a sample rerun and a bulk run ask only their one code, complete or not. Starting a sample run when every active code is complete is refused (409, "every active code is complete") in `search_run._check_can_start`.
- Export (`services/export.py`): the one coding row per (code, highlight) that carries `final` also carries `final_source` (`"human"` or `"ai"`); other rows have null for both. Each `x_tagging.codes` entry has `bulk` (the newest bulk run, current or not: `{run_id, started_at, finished_at, status, stale, answered, failed}`, where `failed` is `failed_requests + missing_answers`; null without one), `completed` (`{at, note, spot_check}` from the newest `completed` row while the code is complete, else null) and `review_counts` (as `bulk_state.review_counts`, batched by `bulk_state.review_counts_many`).
- Only one Jev job runs at a time: a search run or a proposal score starts only under `search_run._start_lock` after `search_run.check_no_jev_job` (409 otherwise). A proposal score mirrors `_Judging`'s failure rules in `drift.score_proposal`, and leaves the scored highlight out of both questions' examples (`exclude_highlight`). Startup marks orphaned running runs and scores failed.
- Keys are read by name only: `TYPESAFE_API_KEY` from the environment, `Tagging/.env`, then `../Codestormer/.env`; `OPENAI_API_KEY` and `OPENAI_BASE_URL` from the environment, then `../backend/.env`. Never print or open any `.env`; check by variable name only.

## 5. Codestormer import contract

- Import reads Codestormer's reconciled JSON (`{version, last_saved, codes:[...]}` with `children`), never the Cortico export, because only the reconciled file carries exemplar text. A Cortico-shaped file (codes with `parent_id`) is rejected with a message.
- Each code's exemplars come from that code's own `exemplars` list. Never read exemplars from `merged_from`; it holds whole copies of merged codes, and only their names are kept (in `x_source`).
- A file with top-level `"kind": "topics"` (written by `scripts/suggest_topics.py`) imports as a topic codebook: flat codes with `source = "topic_pipeline"` and `x_source = {ai_metadata, topic_report}`. Codestormer files are unaffected. Topics are reviewed (kept, edited, retired) in the existing code list, like any code.
- Re-importing creates a new codebook. Older codebooks stay `ACTIVE`; the current one is the newest by id. Judgments don't carry over, so the setup panel asks for an in-page confirm when the current codebook has any (`human_judgments` from `GET /codebooks/current`), and the export lists older codebooks' coding counts in `x_tagging.earlier_codebooks`.

## 6. Pointers

| Doc | Read it when |
|---|---|
| `plan/design.md` | Before changing behaviour. It is the spec: every settled decision. |
| `GLOSSARY.md` | Before naming anything in drift proposals or judgments (verdict, disagreement, outlier, change type). |
| `plan/milestone-1-plan.md` | Before structural changes. Global Constraints, Review Focus and the file map. |
| `plan/milestone-2-plan.md` | Before changing drift proposals: its tasks and Global Constraints. |
| `README.md` | Setup, first use, measured Jev cost, recorded deviations. |
| `ai-sensemaking-prototype/` | Cortico reference code. Gitignored; never modify it. |

- **Drift check:** `onSessionEnd(codeId, count)` from `frontend/src/components/ReviewPane.tsx` (`count` = distinct highlights judged for that code in the session; fires on "Done reviewing" or on leaving after `SESSION_END_MIN_JUDGMENTS = 5`) calls `api.drift` in `App.tsx`, fire-and-forget with at most one request in flight per code. Proposals live in App state per code; the review shows them in `components/ProposalPanel.tsx`.
- **Git:** the remote is `github.com/mdetwiller/tagging` (public). Commit on a branch, never on `main`; never push, open a PR or merge without the user asking, and only merge PRs this session opened.
