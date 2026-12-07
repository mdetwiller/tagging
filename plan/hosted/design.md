# Hosted Tagging for testers: design

Status: draft for review, 2026-12-06.

## 1. Intent

Today the Tagging app runs on one researcher's laptop, over a local SQLite copy of the
Cortico snapshot. The researcher wants to hand it to several testers. Each tester gets a
unique access code. The code opens a private workspace holding:

- a fixed set of Cortico highlights chosen for that tester (the sets come from data not in
  this repo), and
- a copy of a codebook the researcher loads beforehand.

Inside their workspace a tester does everything the researcher does today: judges highlights
(Yes / Edge case / No), refines codes with Jev runs (sample, find more, bulk, rerun) and
edits, drafts and tests drift proposals, marks codes complete. Testers work independently and
never see each other's work. The researcher sees every tester's judgments side by side in one
combined view, to compare how testers apply the same codes.

## 2. Goals, non-goals, anti-goals

Goals
- One access code per tester, opening only that tester's workspace and highlight set.
- Every existing feature works inside a workspace, scoped to its highlight set.
- A combined, read-only view of all testers' human judgments for the researcher.
- Cortico data stored once, in a shared area nothing in the app can write to.
- Local single-user development keeps working (the existing 437 tests keep passing).

Non-goals
- User accounts, passwords, self-signup or Supabase Auth logins. A code is the credential.
- Testers collaborating or seeing each other's work.
- Autoscaling. One backend process serves everyone (see constraints).
- Moving the researcher's existing local judgments into the hosted app.
- Changing a tester's codebook or highlight set after they start (my call: workspaces are
  frozen in this phase; a revised codebook means a new workspace, because re-importing
  creates a new codebook and judgments don't carry over).
- Any researcher login in the hosted app. All researcher work goes through `admin.py`.

Anti-goals (a failure even if everything else works)
- A tester can read another tester's judgments, codes or highlights, by any URL or id.
- Any transcript text is reachable without a valid code.
- Any write to Cortico data.
- Losing the audit trail: the "never delete, status changes only" rules in `CLAUDE.md` §3
  hold in every workspace.
- Data, codes or keys committed to the repo (the GitHub repo is public).

## 3. Constraints found in the code

- **Jev runs and proposal scores run on daemon threads** inside the API process
  (`services/search_run.py:816` `_launch`, `services/drift.py:712`), with in-memory state:
  `_start_lock`, `_threads`, `_cancel` (search_run.py:645-648), `_score_threads`
  (drift.py:504) and the embeddings cache (`embeddings.py:69`). A bulk run takes minutes to
  tens of minutes. So the backend must be **exactly one long-lived process**, never more than
  one replica, and never serverless.
- **Startup** marks orphaned `running` runs and scores failed (`fail_orphaned_runs`,
  `fail_orphaned_scores`). With workspaces this must run for every workspace.
- **Sessions opened outside a request:** 10 direct `TaggingSession()` uses in `app/` besides
  the request dependency (`db.py:50`), 2 in `scripts/`, and 5 direct `CorticoSession()` uses
  in threads and scripts. Each must open its session inside the right workspace.
- **Cortico reads read the whole corpus** in several places: `search_run.py:281` (sample
  draw), `embeddings.py:191`, `topics.py:162`, `jev.py:196`. In a workspace these must see
  only the tester's highlights.
- **Highlight embeddings** are a 28 MB numpy file searched in memory
  (`embeddings.py:266-279`); code vectors are written to local disk on every name or
  definition edit (`embeddings.py:89-98`).
- **No raw SQL or SQLite-only functions** in queries; models use generic `JSON` and naive
  `DateTime`. The move to Postgres is mostly connection setup.
- **Schema rule** (`CLAUDE.md` §3): a new or changed column on an existing table needs the
  user's migration decision. This design adds **no columns to existing tables**.
- **Keys** are read by name from the environment first, then `.env` files
  (`config.py:144-155`). Hosted, they come only from the environment.
- **Frontend** hard-codes `BASE = "http://localhost:8010"` (`frontend/src/lib/api.ts:33`);
  CORS allows only `http://localhost:5176` (`main.py`). localStorage keys
  (`tagging.session.<codeId>`, `CodeList`, `FamilyNote`) are not per workspace.

## 4. Approaches considered

1. **Vercel frontend + one always-on backend container on AWS + Supabase Postgres.**
   Chosen by the user. The run threads, locks, cancel and resume keep working with small
   changes. Costs one small container (about $10/month).
2. **Everything on Vercel.** Rewrite every run and score as short queued batches, with
   cancel and resume in the database. About 1,000 lines of run and scoring code reworked and
   more fragile runs. Rejected: Vercel functions can't hold a minutes-long run.
3. **One separate deployment per tester** (own SQLite, own container). No shared Cortico
   data and no combined view without a merge step. Rejected: it defeats the combined view.

Tenancy, within approach 1:

- **Schema per tester (chosen).** Each workspace is its own Postgres schema with the same
  tables; a request's code picks the schema via `search_path`. Almost no query changes and no
  new columns. Cost: schema changes must be applied to every workspace, and cross-tester
  queries need a union view (which section 5.4 provides).
- *A `workspace_id` column on every table* (rejected): touches all 15 tables and every query,
  and is exactly the migration the schema rule asks about.

## 5. Design

### 5.1 Hosting

| Piece | Where | Notes |
|---|---|---|
| Frontend | Vercel, static Vite build | API base from `VITE_API_BASE`, falling back to `http://localhost:8010` for local dev. |
| Backend | Render web service, one container, exactly 1 instance | Built from `main` with `backend/Dockerfile`; HTTPS from Render. Virginia, next to Supabase `us-east-1`. Changed from AWS on 2026-12-07: the researcher's AWS IAM user has no Lightsail permission. |
| Database | Supabase Postgres | Connect with the direct (session) connection string, not the transaction pooler, because each request sets `search_path`. |
| Highlight vectors | Postgres, `cortico.embedding_blob` | Loaded into memory on first use (replaces the earlier Storage idea: one store, fewer secrets). |
| Secrets | Render environment variables | `DATABASE_URL`, `TYPESAFE_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `SESSION_SECRET`. |

CORS allows the Vercel production domain (and `http://localhost:5176` for local dev).

### 5.2 Database layout

- **`cortico` schema (shared, read-only).** `conversation`, `highlight`, `snippet`,
  `guidequestion`, `project`, loaded once from `acp_pipeline_snapshot.db` by a load script.
  The app's database role has `SELECT` only here.
- **`admin` schema.**
  - `tester`: id, label, schema name, access code hash, created and disabled times. Never
    deleted; disabling is a status change.
  - `tester_highlight`: (tester id, Cortico highlight id), the assigned set.
  - The combined views (5.4).
- **One schema per tester, `t_<slug>`.**
  - The 15 existing tagging tables, created by `create_all` with that schema.
  - Five **views** named like the Cortico tables (`highlight`, `conversation`, `snippet`,
    `guidequestion`, `project`), each selecting from `cortico.*` restricted to the tester's
    assigned highlights. Conversations, snippets and projects are limited to those the
    assigned highlights belong to. No name collides with a tagging table.
  - Because both sets of names sit in one schema, `search_path = t_<slug>` makes every
    existing Cortico and tagging query see only that workspace, unchanged.
  - Writes through the views are refused by privileges (no `INSERT/UPDATE/DELETE` on
    `cortico`) and the Cortico session also sets `default_transaction_read_only = on`, as
    the SQLite engine sets `query_only` today.

### 5.3 Access codes and requests

- The researcher creates a tester with a script (5.6). It prints the code once; only a hash
  is stored. Codes are random and long enough not to be guessable (builder's call on format,
  at least 10 characters).
- `POST /session {code}` checks the hash and returns a signed token naming the tester. The
  frontend keeps it in localStorage and sends it as `Authorization: Bearer`. Wrong codes are
  rate-limited. A bearer token, not a cookie, because the frontend and API are on different
  sites and browsers block cross-site cookies.
- A FastAPI dependency resolves the token to a tester and opens both sessions with
  `SET search_path = t_<slug>`. Every route except `/health` and `/session` requires it.
  Requests without a valid token get 401.
- Background work: a run or score thread receives the tester and opens its own sessions in
  that schema. Every direct `TaggingSession()` and `CorticoSession()` use outside a request goes
  through one helper that takes the tester.
- In-memory run state (`_start_lock`, `_threads`, `_cancel`, `_score_threads`) becomes keyed
  by tester, so "one Jev job at a time" holds per tester. There is no cap across testers and
  no Jev budget (the user's decision); TypeSafe 429s are handled by the existing backoff.
- Startup runs `fail_orphaned_runs` and `fail_orphaned_scores` for every tester schema.
- Frontend localStorage keys gain the tester id, so two testers on one browser don't share
  review-session counts or drafts.
- The `/export` link is fetched with the token and saved as a file, since a plain link can't
  carry the header.

### 5.4 Combined view for the researcher

- `admin.all_judgments`: one row per human `coding` row across every tester schema, with
  tester label, code (name in that tester's codebook, plus the original imported code key),
  highlight id, highlight text, verdict, edge-case mark, and time. Rebuilt as a `UNION ALL`
  whenever a tester is added.
- Codes are matched across testers by `code.origin_id`, the original id set at import
  (`codebook_import.py:79`), because each tester may rename or edit their copy. Codes a
  tester adds themselves have no `origin_id`; they appear in the view under their own name,
  unmatched.
- The researcher reads it in the Supabase table editor or SQL editor, and gets a CSV export
  from the admin script. No in-app screen for it in this phase.

### 5.5 Embeddings and paid calls

- Each tester's set is about 600 highlights. Hosted mode sets `search.sample_size` to 100
  (the user's decision); the other search, bulk and spot-check settings stay as they are.
- Highlight vectors are embedded once for the whole corpus by the researcher (the existing
  confirmed `POST /embeddings` flow, run locally or by the admin script), stored in
  `cortico.embedding_blob`, and shared by all workspaces. Find-more ranks only the tester's assigned
  highlights.
- Code vectors are per workspace (each tester's code text differs). They are stored in the
  tester's schema in a new table, `embedding_blob` (row `"codes"`; the name is free in
  `db/schema.sql` and the Cortico names), not on local disk. The automatic re-embed after an edit stays.
- The drift daily token cap (`drift.daily_token_cap`) applies per tester, as it naturally
  does per schema.
- Testers start Jev runs and drift drafts themselves; that is the purpose. The "ask the user
  before a paid call" rule in `CLAUDE.md` §4 binds Claude, not testers.

### 5.6 Researcher tools

`backend/scripts/admin.py`, run by the researcher against the hosted database:

- `load-cortico`: copy the snapshot into the `cortico` schema (once).
- `embed-highlights`: embed the loaded highlights into `cortico.embedding_blob`.
- `add-tester --label <name> --highlights <file> --codebook <file>`: create the schema,
  tables and views, import the codebook, assign highlights, rebuild the combined view, print
  the code. Optional `--marks <file>` copies preset facilitator marks into the workspace
  (my call: preset marks keep testers' judgments comparable, since facilitator turns are left
  out of samples and agreement; testers can still mark more).
- `disable-tester`, `new-code` (replace a lost code), `export-judgments` (CSV of the
  combined view).

In hosted mode testers can't import a codebook or start the full embedding: "Researcher
setup" is hidden and the import and full-embed routes return 403. Those happen only through
the script (the user's decision). Getting started, topic editing and everything else stays
available to testers.

### 5.7 Local development and tests

- With no `DATABASE_URL`, the app runs as today: SQLite, one workspace, no code needed. The
  existing tests run in this mode and keep passing.
- Tenancy tests (isolation between two testers, read-only Cortico views, token checks,
  per-tester locks) run against a local Postgres (Supabase CLI `supabase start`); they are
  skipped when it isn't running. Still no network calls; Jev and OpenAI stay faked.

## 6. Left to the builder

- Lightsail vs Fargate, region, container image layout, health check.
- Token format and lifetime; code format and the rate limit on `/session`.
- Name of the per-workspace code-vector table.
- How `create_all` targets a schema (`schema_translate_map` or `search_path` at create time).
- Whether `pytest` moves to a dev requirements file.

## 7. Decisions from the user (2026-12-06)

- Testers can't import a codebook; the researcher works through the script.
- About 600 highlights per tester; sample runs draw 100.
- No cap on Jev runs.
- Cortico transcript text may be hosted on Supabase and AWS. The highlights already exist in
  Cortico; no highlighting pipeline is run.

- The tester highlights are new Cortico highlights, not in `acp_pipeline_snapshot.db`. All
  testers work from the same set of about 600, so the combined view compares testers
  highlight by highlight.

## 8. Consequences of the highlight decision (my calls)

- The `cortico` schema holds the new highlights, plus the conversations, snippets,
  guide questions and projects they belong to, loaded by `admin.py load-cortico <file>`. The
  snapshot itself is not uploaded.
- `admin.tester_highlight` stays, and `add-tester` assigns the whole loaded set by default.
  That keeps different sets possible later at no extra cost.
- The ~600 highlights are embedded once by the script (well under $0.01 with
  `text-embedding-3-small`), and the vectors are stored in `cortico.embedding_blob`.
- The loader's input format is not settled until the user provides the highlights file. The
  loader maps it onto the five Cortico tables the app already reads (`models_cortico.py`), so
  the rest of the design doesn't depend on that format.

## 9. The highlights file

Source: `data/cortico/project_231_highlights.json` (gitignored), fetched 2026-12-06 from the
Cortico V2 API for project 231 (codebook 266).

- `highlights`: 908 highlights from 37 conversations, all `is_active`, type
  `highlight_community`. The `removed` section (internal, no codes, duplicates, contained:
  147 ids) lists ids that are already absent from `highlights`; the loader skips any id in
  `removed` anyway, so a later file that keeps them is still handled. The user said "about
  600"; the file has 908 after removals, and sample runs of 100 still fit.
- None of the highlight or conversation ids are in `acp_pipeline_snapshot.db`, so the
  `cortico` schema is loaded only from this file.
- Mapping onto `models_cortico.py`: `highlight.id` = `id`, `text` = `content`,
  `conversation_id`, `start_offset` / `end_offset` = `audio_start_offset` /
  `audio_end_offset`, `created_at`; `conversation` rows from `conversation_id`,
  `conversation_title` and `project_id`; one `project` row (231).
- No speaker turns (`snippet`) or guide questions are in the file. In the app only the
  offline topic pipeline (`services/topics.py`) reads them, so their views are empty in
  hosted mode and nothing testers use is affected.
- Not loaded: `user_id`, `user_name`, `secret`, `highlight_share_id`, `listen_count` (who
  made each highlight and share secrets don't belong in the hosted database).
- Each highlight carries `codes` (2 to 6 Cortico code names, 70 distinct, from codebook 266).
  These are the existing human codings in Cortico. They are loaded into a new shared table,
  `cortico.cortico_code` (highlight id, Cortico code name), for the researcher's combined
  view only (the user's decision). No tester view exposes them.

## 10. Codebook and combined view (user's decisions, 2026-12-06)

- Testers start from a Codestormer reconciled codebook, imported by `add-tester --codebook`
  through the existing import (`CLAUDE.md` §5 contract). Every tester gets the same file.
- `admin.all_judgments` gains a `cortico_codes` column: the highlight's Cortico code names,
  newline-joined, as a reference. It is not matched to Codestormer codes.
