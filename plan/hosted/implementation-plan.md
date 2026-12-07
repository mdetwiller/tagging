# Hosted Tagging for Testers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the Tagging app hosted, with one private workspace per tester (opened by an
access code) over a shared, read-only set of 908 Cortico highlights, and a combined view of
every tester's judgments for the researcher.

**Architecture:** One FastAPI process on AWS talks to Supabase Postgres. Each tester is a
Postgres schema `t_<slug>`; a request's access token sets a context variable, and every
session's transaction runs `SET LOCAL search_path` to that schema, so existing queries are
unchanged. Cortico data lives once in a `cortico` schema, exposed in each tester schema
through read-only views. With no `DATABASE_URL` the app runs as today on SQLite.

**Tech Stack:** FastAPI, SQLAlchemy 2.0, psycopg 3, Postgres 16 (Supabase), React 19 + Vite
on Vercel, Docker on AWS (Lightsail container service or ECS Fargate).

**Spec:** `plan/hosted/design.md`

**Estimate:** Claude's active working time about 5–7 hours over the 9 tasks (about 30
build/test cycles). Time needed from the user: about 1.5 hours to create the Supabase
project, AWS container service and Vercel project, paste secrets, and approve each outward
step, plus their own testing with a tester code. Biggest risk: the existing 437 tests run
against Postgres for the first time in Task 1 and may expose SQLite-only behaviour (naive
datetimes, ordering, type coercion) in many places.

## Global Constraints

- Work in this worktree on branch `worktree-hosted-testers`. Never push, deploy, or open a PR without the user asking.
- Never write to `../acp_pipeline_snapshot.db`, `db/tagging.db` or `data/` of the main checkout. Never open any `.env`.
- Local mode (no `DATABASE_URL`) must behave exactly as today; `cd backend && .venv/bin/python -m pytest -q` stays at 437 passed, 1 skipped (plus new tests).
- No new or changed columns on existing tables. New tables only.
- `search_path` is only ever set with `SET LOCAL` inside a transaction, never `SET`, because pooled connections are reused across testers.
- A schema name is used in SQL only after matching `^t_[a-z0-9_]{1,40}$`, and is always double-quoted.
- The app's database role has `SELECT` only on `cortico.*` and on `admin.tester`, `admin.tester_highlight`; Cortico sessions also run `SET LOCAL transaction_read_only = on`.
- Hosted search sample size is 100 (`hosted.sample_size` in `config.yaml`); every other setting is unchanged.
- No cap on Jev runs across testers; "one Jev job at a time" holds per tester.
- Testers can't import a codebook or start the full embedding: `POST /codebooks/import` and `POST /embeddings` return 403 in hosted mode.
- Not loaded from the highlights file: `user_id`, `user_name`, `secret`, `highlight_share_id`, `listen_count`.
- Cortico's existing codes appear only in `admin.all_judgments`; no tester route returns them.
- Rows are never deleted (existing `CLAUDE.md` §3 rule); a disabled tester is `disabled_at` set.
- Update `CLAUDE.md` in the same commit as any behaviour it describes.
- Tests never call the network. Postgres tests use a local Docker Postgres and are skipped when `TAGGING_TEST_PG_URL` is unset.

## Review Focus

- Two testers' requests interleaved on the same pooled connection: each sees only its own rows (a leaked `search_path` would show the other's codes).
- Tester A's background bulk run keeps writing into A's schema while tester B makes requests; run ids collide across schemas (both have `search_run.id = 1`), so cancel for B's run 1 must not stop A's run 1.
- A disabled tester's still-valid token gets 401 on the next request.
- An access code typed with spaces or lower case still works; 10 wrong codes from one IP in 10 minutes get 429.
- An `INSERT`/`UPDATE` against a tester's `highlight` view is refused.

Each line has a test in the owning task (Tasks 2, 2, 5, 5, 4).

---

### Task 1: Postgres connection mode and test harness

**Files:**
- Modify: `backend/requirements.txt` (add `psycopg[binary]==3.2.3`)
- Modify: `backend/app/config.py` (hosted fields), `backend/config.yaml` (`hosted:` section)
- Modify: `backend/app/db.py` (engine selection)
- Modify: `backend/app/main.py` (`/health` returns `hosted`, CORS origins from config)
- Modify: `backend/tests/conftest.py` (Postgres mode)
- Test: `backend/tests/test_hosted_config.py`

**Interfaces:**
- Produces: `Config.database_url: str | None` (env `DATABASE_URL`), `Config.hosted -> bool` (true when `database_url` is set), `HostedConfig` with `sample_size: int = 100`, `allowed_origins: list[str]`, `token_ttl_hours: int = 720`, `login_max_failures: int = 10`, `login_window_seconds: int = 600`; `get_config()` sets `search.sample_size = hosted.sample_size` when hosted. `db.tagging_engine` uses `DATABASE_URL`, else `TAGGING_TEST_PG_URL` (tests only), else today's SQLite file. `db.cortico_engine` uses `DATABASE_URL` when hosted, else today's read-only SQLite snapshot. Postgres engines use `pool_pre_ping=True`. `TAGGING_TEST_PG_URL` never makes the app hosted (no tokens, sample size stays 200), so the existing suite runs unchanged against Postgres. `GET /health -> {"ok": true, "hosted": bool}`.
- `config.yaml` `hosted.allowed_origins`: `["http://localhost:5176"]` plus the Vercel domain added in Task 9. Local mode keeps `["http://localhost:5176"]`.

- [ ] **Step 1:** Start the test database: `docker run -d --name tagging-pg -p 54329:5432 -e POSTGRES_PASSWORD=test postgres:16`. Expected: `docker ps` lists `tagging-pg`.
- [ ] **Step 2: Write failing tests** in `test_hosted_config.py`: `test_local_mode_by_default` (`get_config().hosted is False`, `/health` returns `{"ok": True, "hosted": False}`); `test_hosted_sample_size` (with `DATABASE_URL` set and `get_config.cache_clear()`, `get_config().search.sample_size == 100`; restore afterwards).
- [ ] **Step 3:** Run `.venv/bin/python -m pytest tests/test_hosted_config.py -q`. Expected: FAIL.
- [ ] **Step 4:** Implement the interfaces above. Add `pytest` to a new `backend/requirements-dev.txt` and remove it from `requirements.txt`.
- [ ] **Step 5:** Add Postgres mode to `conftest.py`: when `TAGGING_TEST_PG_URL` is set, before importing the app, create a fresh schema `t_test_<random>` on that server and point the tagging engine at it via a test-only env `TAGGING_TEST_PG_SCHEMA` that `db.py` honours by issuing `SET LOCAL search_path` in a `Session` `after_begin` listener (Task 2 replaces this with the tenant listener; keep the env as its fallback for tests). Cortico stays the SQLite snapshot in this mode, so data-asserting tests keep working. Drop the schema at session end.
- [ ] **Step 6:** Run the whole suite both ways. `.venv/bin/python -m pytest -q` → 437+2 passed, 1 skipped. `TAGGING_TEST_PG_URL=postgresql+psycopg://postgres:test@localhost:54329/postgres .venv/bin/python -m pytest -q` → same count. Fix Postgres failures in the services (expected: naive vs aware datetimes, implicit ordering, boolean/str comparisons); each fix must keep SQLite green.
- [ ] **Step 7:** Commit `Hosted: Postgres mode behind DATABASE_URL`. Update `CLAUDE.md` §2 (Postgres test command, `/health` shape, requirements-dev).

### Task 2: Tenant context and per-tester in-memory state

**Files:**
- Create: `backend/app/tenant.py`
- Modify: `backend/app/db.py`, `backend/app/services/search_run.py`, `backend/app/services/drift.py`, `backend/app/services/embeddings.py`, `backend/app/main.py`
- Test: `backend/tests/test_tenant.py` (Postgres only)

**Interfaces:**
- Produces in `tenant.py`: `current_schema: ContextVar[str | None]` (default `None`); `@contextmanager use_schema(schema: str)` (validates the name, sets and resets the var); `def tenant_key() -> str` (`current_schema.get() or "local"`); `def start_thread(target, *, name: str, args=()) -> threading.Thread` (daemon thread that runs `target` inside `contextvars.copy_context()`).
- `db.py`: `after_begin` listeners on `TaggingSession` run `SET LOCAL search_path TO "<schema>", public`, and on `CorticoSession` the same plus `SET LOCAL transaction_read_only = on`, whenever `current_schema.get()` is set. Nothing is issued in SQLite mode.
- `search_run`: `_start_lock` becomes `def _lock() -> threading.Lock` returning a per-`tenant_key()` lock (created under a module lock); `_threads` and `_cancel` are keyed by `(tenant_key(), run_id)`. Same for `drift._score_threads`. Every `threading.Thread(...)` in these modules becomes `tenant.start_thread(...)`. Public signatures (`start_run`, `start_bulk`, `cancel`, `resume_bulk`, `start_score`, `fail_orphaned_runs`, `fail_orphaned_scores`) don't change.
- `embeddings._cache` is keyed by `(tenant_key(), kind)`.

- [ ] **Step 1: Write failing tests** (marked to skip without `TAGGING_TEST_PG_URL`; they create schemas `t_a` and `t_b` with `create_all` via `schema_translate_map`):
  - `test_search_path_isolates_schemas`: insert a `codebook` under `use_schema("t_a")`, then under `use_schema("t_b")` `select count(*) from codebook` is 0, then 1 again under `t_a`, using one engine with `pool_size=1` so the same connection is reused.
  - `test_bad_schema_name_rejected`: `use_schema('t_a"; drop')` raises `ValueError`.
  - `test_thread_keeps_schema`: a thread started with `start_thread` inside `use_schema("t_a")` reads `current_schema.get() == "t_a"`.
  - `test_cancel_scoped_by_tenant`: register a fake `_cancel` event for run 1 in `t_a` and in `t_b`; `cancel(1)` under `t_b` sets only `t_b`'s event (stub the DB status check).
- [ ] **Step 2:** Run with `TAGGING_TEST_PG_URL=...`. Expected: FAIL.
- [ ] **Step 3:** Implement the interfaces above.
- [ ] **Step 4:** Run `test_tenant.py` (PASS), then the whole suite in both modes (same counts as Task 1).
- [ ] **Step 5:** Commit `Hosted: per-tester schema context`. Update `CLAUDE.md` §4 (one Jev job at a time per tester; run state keyed by tester).

### Task 3: Embedding storage in the database

**Files:**
- Modify: `backend/app/models.py` (new table), `backend/app/services/embeddings.py`
- Test: `backend/tests/test_embeddings_hosted.py`

**Interfaces:**
- Produces: model `EmbeddingBlob` (`__tablename__ = "embedding_blob"`: `kind: str` primary key, `ids: JSON`, `vectors: LargeBinary` (float32 bytes, row-major), `dim: int`, `updated_at: DateTime`). In each tester schema it holds `"codes"`; the shared copy in `cortico.embedding_blob` holds `"highlights"` (created by Task 4).
- `embeddings._load(kind)` / `_save(kind, ids, vectors)` keep their signatures; when hosted they read/write `EmbeddingBlob` (codes via `TaggingSession`, highlights read via `CorticoSession` from `cortico.embedding_blob`; the app never writes highlights). Local mode keeps files.
- `rank_candidates(code_id)` returns only ids present in the current `highlight` table/view (the tester's set).
- This replaces Supabase Storage in the design; update `design.md` §5.1 and §5.5 to say so (fewer secrets, one store).

- [ ] **Step 1: Write failing tests** (Postgres only; the test creates `cortico.embedding_blob` itself, since Task 4 owns its real creation): `test_code_vectors_roundtrip_per_tester` (save codes under `t_a`, load under `t_a` equals, load under `t_b` is empty); `test_rank_limited_to_view` (highlights blob holds ids 1–3, tester view holds 1–2 → result ⊆ {1, 2}).
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the file (PASS) and the whole suite in both modes.
- [ ] **Step 5:** Commit `Hosted: embeddings in the database`.

### Task 4: Admin schema, Cortico loader and tester workspaces

**Files:**
- Create: `backend/app/models_admin.py`, `backend/app/services/workspaces.py`, `backend/scripts/admin.py`
- Test: `backend/tests/test_workspaces.py` (Postgres only), fixture `backend/tests/fixtures/highlights_small.json` (5 invented highlights in 2 conversations, same shape as `project_231_highlights.json`, with one id listed under `removed.contained`)

**Interfaces:**
- `models_admin.py` (`AdminBase`, `schema="admin"`): `Tester` (`id` int pk, `label` str unique, `schema_name` str unique, `code_hash` str unique, `created_at`, `disabled_at` nullable), `TesterHighlight` (`tester_id`, `highlight_id`, composite pk). In `schema="cortico"`: `CorticoCode` (`highlight_id`, `code_name`, composite pk).
- `workspaces.py`:
  - `setup_database(admin_engine, app_role: str, app_password: str) -> None`: creates schemas `admin`, `cortico`, the role (LOGIN), and grants per Global Constraints. Idempotent.
  - `load_cortico(admin_engine, data: dict) -> dict`: creates the five Cortico tables in `cortico` (`CorticoBase.metadata` with `schema_translate_map={None: "cortico"}`), `cortico.cortico_code` and `cortico.embedding_blob`; inserts highlights per design §9 mapping, skipping any id in `removed.*`; returns `{"highlights": n, "conversations": n, "codes": n}`. Re-running with the same file inserts nothing new.
  - `embed_highlights(admin_engine, client) -> int`: embeds every `cortico.highlight` text with `text-embedding-3-small` and writes `cortico.embedding_blob` `"highlights"`.
  - `add_tester(admin_engine, label: str, codebook: dict, marks: list[dict] | None) -> tuple[Tester, str]`: slug from label → `t_<slug>`; creates the schema, `Base.metadata.create_all` in it, the five views (`highlight` joined to `admin.tester_highlight` for this tester; `conversation`, `project` limited to those highlights; `snippet`, `guidequestion` limited by conversation), grants the app role DML on its tables and SELECT on its views, assigns every `cortico.highlight` id, imports the codebook with `codebook_import.import_reconciled` inside `use_schema`, writes `marks` as `highlight_mark` rows, rebuilds the combined view, and returns the tester and the plain code (12 chars from `ABCDEFGHJKMNPQRSTUVWXYZ23456789`, `code_hash` = sha256 of the normalized code).
  - `normalize_code(code: str) -> str`: strip spaces and hyphens, upper-case.
  - `disable_tester(admin_engine, label) -> None`, `new_code(admin_engine, label) -> str`, `migrate(admin_engine) -> None` (`create_all` in every tester schema).
- `main.lifespan` in hosted mode skips `create_all` and, for each `Tester` with `disabled_at` null, runs `fail_orphaned_runs`/`fail_orphaned_scores` inside `use_schema(tester.schema_name)` (test: `test_startup_fails_orphans_per_tester`, a `running` run in `t_a` and `t_b` both become `failed`).
- `scripts/admin.py` subcommands map 1:1: `setup-db`, `load-cortico <file>`, `embed-highlights` (prints the token estimate and requires `--confirm`), `add-tester --label --codebook [--marks]`, `disable-tester`, `new-code`, `migrate`, `rebuild-views`, `export-judgments --out FILE`. Reads `ADMIN_DATABASE_URL` and `APP_DB_PASSWORD` from the environment only.

- [ ] **Step 1: Write failing tests:** `test_load_cortico_counts_and_skips_removed` (fixture → 4 highlights, 2 conversations; no `user_name` column anywhere in `cortico`); `test_load_cortico_idempotent`; `test_add_tester_isolated` (two testers; codebook from `tests/fixtures/reconciled_small.json` imported in each; codes in `t_a` and `t_b` are separate rows; each `highlight` view returns 4 rows); `test_view_refuses_writes` (as the app role, `insert into t_a.highlight ...` raises a permission error); `test_codes_hidden_from_tester` (app role can't select `cortico.cortico_code`); `test_normalize_code` (`" abcd-efgh 2345 "` → `"ABCDEFGH2345"`).
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the file (PASS) and the whole suite in both modes.
- [ ] **Step 5:** Commit `Hosted: admin script, Cortico loader, tester workspaces`. Add the `admin.py` commands to `CLAUDE.md` §2 and the embedding cost to §4.

### Task 5: Access codes, tokens and hosted-only route rules

**Files:**
- Create: `backend/app/auth.py`, `backend/app/routers/session.py`
- Modify: `backend/app/main.py`, `backend/app/routers/codebook.py`, `backend/app/routers/embeddings.py`
- Test: `backend/tests/test_auth.py` (token unit tests run everywhere; route tests Postgres only)

**Interfaces:**
- `auth.py`: `make_token(tester_id: int, now: datetime) -> str` and `read_token(token: str, now: datetime) -> int | None` (HMAC-SHA256 over `"<tester_id>.<expiry epoch>"` with `SESSION_SECRET`, expiry `hosted.token_ttl_hours`); `class TenantMiddleware` (pure ASGI). In hosted mode, for every path except `/health` and `/session` and every `OPTIONS` request, it reads `Authorization: Bearer`, loads the tester (401 `{"detail": "Enter your access code"}` if the token is invalid, expired, or the tester is disabled), and runs the rest of the request inside `use_schema(tester.schema_name)`. Local mode passes through.
- `POST /session {code}` → `{"token", "tester": {"id", "label"}}`; wrong code 401; more than `hosted.login_max_failures` failures from one client IP in `login_window_seconds` → 429. `GET /session/me` → `{"id", "label"}`.
- `main.py`: add `TenantMiddleware` before `CORSMiddleware` (so CORS is outermost); CORS origins from `hosted.allowed_origins` when hosted.
- `POST /codebooks/import` and `POST /embeddings` return 403 `{"detail": "Only the researcher can do this, with the admin script"}` when hosted.

- [ ] **Step 1: Write failing tests:** `test_token_roundtrip`, `test_token_expired`, `test_token_tampered`; Postgres route tests: `test_no_token_401`, `test_login_then_codes_scoped` (tester A sees only A's codes via `GET /codes`), `test_disabled_tester_401`, `test_code_normalized_login`, `test_login_rate_limited_429`, `test_import_forbidden_hosted`, `test_two_testers_interleaved` (alternate 20 requests between A and B on a `pool_size=1` engine; each always sees its own codebook id).
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the file (PASS) and the whole suite in both modes.
- [ ] **Step 5:** Commit `Hosted: access codes and per-tester requests`. Update `CLAUDE.md` (no auth in local mode; token auth in hosted mode; the two 403 routes).

### Task 6: Combined view and judgments export

**Files:**
- Modify: `backend/app/services/workspaces.py`, `backend/scripts/admin.py`
- Test: `backend/tests/test_workspaces.py`

**Interfaces:**
- `rebuild_combined_view(admin_engine) -> None`: `create or replace view admin.all_judgments` as a `UNION ALL` over every tester schema of the newest human `coding` row (`is_ai_generated = false`) per (code, highlight), with columns `tester_label, highlight_id, highlight_text, code_origin_id, code_name, verdict (status: applied | not_applied), edge_case (bool: newest highlight_mark kind edge_case for that code and highlight is set), judged_at, cortico_codes` (Cortico code names for the highlight, newline-joined, sorted). Facilitator-marked highlights stay in, with a `facilitator` bool column. Called by `add_tester` and `rebuild-views`.
- `export_judgments(admin_engine, out: Path) -> int`: writes the view as CSV ordered by `highlight_id, code_origin_id, tester_label`; returns the row count.

- [ ] **Step 1: Write failing tests:** `test_combined_view_matches_by_origin` (A and B judge the same highlight for the same imported code, A renames the code; the view has two rows with the same `code_origin_id` and the two names); `test_combined_view_latest_verdict` (A says yes then no → one row, `not_applied`); `test_combined_view_cortico_codes`; `test_export_csv_rows`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the file and the whole suite in both modes.
- [ ] **Step 5:** Commit `Hosted: combined judgments view`.

### Task 7: Frontend for hosted mode

**Files:**
- Modify: `frontend/src/lib/api.ts`, `frontend/src/App.tsx`, `frontend/src/lib/session.ts`, `frontend/src/components/CodeList.tsx`, `frontend/src/components/FamilyNote.tsx`, the sidebar component that shows "Researcher setup"
- Create: `frontend/src/components/AccessCode.tsx`, `frontend/src/lib/storage.ts`, `frontend/.env.example` (`VITE_API_BASE=`)

**Interfaces:**
- `api.ts`: `BASE = import.meta.env.VITE_API_BASE || "http://localhost:8010"`; `request` sends `Authorization: Bearer <token>` when `localStorage["tagging.token"]` is set, and on 401 removes it and dispatches `window` event `"tagging:unauthorized"`; new `api.health(): Promise<{ok: boolean; hosted: boolean}>`, `api.login(code: string): Promise<{token: string; tester: {id: number; label: string}}>`, `api.me()`; `exportUrl` is replaced by `api.downloadExport(): Promise<void>` (fetch with the header, save the blob as `tagging-export.json`).
- `storage.ts`: `scopedKey(key: string): string` returns `key` locally, `key` with `tagging.` replaced by `tagging.t<testerId>.` when a tester is signed in. The three existing keys go through it.
- `App.tsx`: on load calls `api.health()`; when hosted and there is no token (or on `"tagging:unauthorized"`), renders `AccessCode` (one input "Access code", one filled button "Open", the server's error text below) instead of the app; shows the tester label at the bottom of the sidebar with a quiet "Sign out". When hosted, "Researcher setup" is not rendered.

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** Run `npx tsc -b --noEmit`, `npm run lint`, `npm run build`. Expected: all exit 0, no new lint warnings.
- [ ] **Step 3:** Check local mode in the browser: backend on 8010 against a scratch `TAGGING_DB_PATH` copy, frontend on 5176. The app opens with no code screen, as today.
- [ ] **Step 4:** Check hosted mode in the browser against the Docker Postgres with two testers made by `admin.py` from `tests/fixtures/highlights_small.json`: the code screen appears; a wrong code shows the error; tester A's code opens A's workspace; a verdict as A is not visible after signing in as B; export downloads.
- [ ] **Step 5:** Commit `Hosted: access code screen and API base`. Update `CLAUDE.md` §1/§6 (Getting started note: hosted testers never see Researcher setup).

### Task 8: Container image

**Files:**
- Create: `backend/Dockerfile`, `backend/.dockerignore`

**Interfaces:**
- Image: `python:3.12-slim`, installs `requirements.txt` only, copies `app/`, `config.yaml`, `scripts/`; `CMD uvicorn app.main:app --host 0.0.0.0 --port 8010 --workers 1`; health check `GET /health`. `.dockerignore` excludes `.env`, `.venv`, `tests/`, `__pycache__`, any `*.db`.

- [ ] **Step 1:** `docker build -t tagging-api backend`. Expected: success.
- [ ] **Step 2:** Run it against the Docker Postgres (`docker run --rm -p 8011:8010 -e DATABASE_URL=... -e SESSION_SECRET=test tagging-api`) and `curl localhost:8011/health`. Expected: `{"ok":true,"hosted":true}`.
- [ ] **Step 3:** Commit `Hosted: backend container`.

### Task 9: Deploy runbook and first deploy (each outward step needs the user's go-ahead)

**Files:**
- Create: `plan/hosted/runbook.md`
- Modify: `backend/config.yaml` (`hosted.allowed_origins` gains the Vercel domain), `README.md`, `CLAUDE.md` (§4: there is now a deployment; secrets list)

**Interfaces:**
- Runbook sections, each with the exact command and the expected result: Supabase project (region matching AWS; session-pooler connection string), `admin.py setup-db`, `load-cortico data/cortico/project_231_highlights.json` (expect 908 highlights, 37 conversations), `embed-highlights --confirm` (well under $0.01), container push and service (desired count 1; env `DATABASE_URL` (app role), `SESSION_SECRET`, `TYPESAFE_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`), Vercel project (root `frontend`, env `VITE_API_BASE`), `add-tester` per tester, handing out codes, `export-judgments`.

- [ ] **Step 1:** Write the runbook. Ask the user to authorize the Supabase and Vercel connectors via `/mcp` and to confirm the AWS account and region.
- [ ] **Step 2:** With the user's go-ahead, run each runbook step, checking each expected result. Paid or outward steps (embedding, image push, deploy, Vercel production) each get their own go-ahead.
- [ ] **Step 3:** End-to-end check on the deployed URL with two test testers: login, verdict isolation, a sample run of 100 for one code, export. Then `disable-tester` the two test testers.
- [ ] **Step 4:** Commit `Hosted: runbook and deployment notes`.
