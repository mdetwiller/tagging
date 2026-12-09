# Hosted mode: deploy runbook

This runbook puts the Tagging app online for several testers. The database is Supabase
Postgres, the backend is one container on a Render web service, and the
frontend is a static Vite build on Vercel. Each tester opens the Vercel URL, types the access
code the researcher gave them, and works in a private workspace; the researcher reads every
tester's verdicts through `admin.all_judgments` and `export-judgments`. Design:
`plan/hosted/design.md` §5.

## How to use this runbook

- **"Ask first"** marks a step that costs money or is outward-facing (creates a cloud
  resource, deploys, publishes a URL, or hands something to a tester). Claude does not run
  such a step without the user's go-ahead for that step; one go-ahead never covers the next.
- **Secrets are never pasted into chat and never committed.** Export them in your own terminal
  (the commands below read them from the environment), or paste them straight into the
  Supabase, Render or Vercel dashboard. Claude checks them by name only (for example
  `test -n "$SESSION_SECRET" && echo set`).
- Commands are one line each. Replace every `<angle bracket>` placeholder. Commands run from
  the Tagging repository root unless they start with `cd`.
- `data/` is gitignored, so a git worktree has no `data/cortico/`. Run the admin script from
  the main checkout (`Tagging/backend`), or pass the highlights file's absolute path.
- Pick one region and use it everywhere (`<region>`, for example `us-east-1`). It must be a
  Supabase region next to a Render region (`us-east-1` sits by Render's Virginia), because every request
  crosses from the container to the database.

## Values you will collect

| Name | Where it comes from | Secret |
|---|---|---|
| `<region>` | Your choice (step 1) | No |
| `<project-ref>` | Supabase project URL, `https://supabase.com/dashboard/project/<project-ref>` | No |
| `<pooler-host>` | Supabase "Connect" dialog, "Direct", then the Session pooler method, for example `aws-1-<region>.pooler.supabase.com` (the `aws-N` number varies by project) | No |
| `<db-password>` | Supabase project's database password (the `postgres` user) | Yes |
| `APP_DB_PASSWORD` | `openssl rand -base64 24 \| tr -d '/+='` (step 2) | Yes |
| `SESSION_SECRET` | `openssl rand -hex 32` (step 7) | Yes |
| `TYPESAFE_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL` | Your existing keys | Yes (`OPENAI_BASE_URL` is not, but keep it with the keys) |
| `<vercel-domain>` | Vercel production domain (step 5), for example `tagging-xyz.vercel.app` | No |
| `<render-domain>` | Render service URL (step 7), for example `tagging-api.onrender.com` | No |

## 1. Supabase project (Ask first)

Needs: a Supabase account.

1. In the Supabase dashboard, create a project in `<region>`. Save the database password in
   your password manager; it is `<db-password>`.
2. Open "Connect" and copy the **Session pooler** string (port 5432 on the pooler host; it
   works over IPv4). Do not use the transaction pooler (port 6543), because each request sets
   `search_path` for the whole session.
3. In your own terminal, export the admin URL. The driver must be `postgresql+psycopg`, and the
   pooler expects the user as `<role>.<project-ref>`:

```
export ADMIN_DATABASE_URL='postgresql+psycopg://postgres.<project-ref>:<db-password>@<pooler-host>:5432/postgres?sslmode=require'
```

4. Connect test (prints `postgres`):

```
cd backend && .venv/bin/python -c "import os,sqlalchemy as s; print(s.create_engine(os.environ['ADMIN_DATABASE_URL']).connect().execute(s.text('select current_user')).scalar())"
```

Expected: `postgres`. If it fails to connect and your network has IPv6, use the direct
connection string instead (`db.<project-ref>.supabase.co:5432`, user `postgres` with no
`.<project-ref>` suffix).

Free tier: 500 MB of database and the project pauses after a week without activity. If either
matters for the testing period, upgrade to Pro (see "What it costs").

## 2. Create the schemas and the app role: `admin.py setup-db`

Needs: `ADMIN_DATABASE_URL` from step 1.

```
export APP_DB_PASSWORD="$(openssl rand -base64 24 | tr -d '/+=')"
```

```
cd backend && .venv/bin/python scripts/admin.py setup-db
```

Expected: the schemas `admin` and `cortico` and the login role `tagging_app` with its grants.
A re-run is safe and resets the role's password to the current `APP_DB_PASSWORD`. Keep
`APP_DB_PASSWORD` in your password manager; step 7 needs it.

Then check that the app role signs in through the pooler, which wants the user name
`tagging_app.<project-ref>`:

```
export DATABASE_URL="postgresql+psycopg://tagging_app.<project-ref>:${APP_DB_PASSWORD}@<pooler-host>:5432/postgres?sslmode=require"
```

```
cd backend && .venv/bin/python -c "import os,sqlalchemy as s; print(s.create_engine(os.environ['DATABASE_URL']).connect().execute(s.text('select current_user')).scalar())"
```

Expected: `tagging_app`. If the pooler refuses the role, use the direct connection string with
the plain user `tagging_app` (IPv6 networks only), and note which form worked, because step 7
uses the same `DATABASE_URL`. Run `unset DATABASE_URL` afterwards, so a local backend or test
run in this terminal doesn't use the hosted database.

## 3. Load the Cortico highlights: `admin.py load-cortico`

Needs: `ADMIN_DATABASE_URL`; the main checkout's `data/cortico/project_231_highlights.json`.

```
cd backend && .venv/bin/python scripts/admin.py load-cortico ../data/cortico/project_231_highlights.json
```

Expected: the rows added, including **908 highlights** and **37 conversations**. It is
idempotent (a re-run adds 0 rows) and also grants `tagging_app` `SELECT` on the Cortico
tables.

### 3b. Speaker names: `fetch_speakers.py`, then `admin.py load-speakers`

The export names who made each highlight, not who speaks in it. The speakers come from Cortico's
`GET /v2/highlights/{id}/transcript` (free; it uses your Cortico key, `CORTICO_API_KEY` in the
environment or `Tagging/.env`; never printed). Needs the main checkout's highlights file.

```
cd backend && .venv/bin/python scripts/fetch_speakers.py ../data/cortico/project_231_highlights.json --dry-run
```

Expected: `908 highlights; 0 already in …project_231_speakers.json; 908 requests (about 8 min).`
Then the same command without `--dry-run`. It prints progress every 50 and writes
`data/cortico/project_231_speakers.json` (gitignored) as it goes; if it stops, run it again and
it asks only for the rest. Expected at the end: `Wrote …: N of 908 highlights have a speaker;
M not found in Cortico.`

```
cd backend && .venv/bin/python scripts/admin.py load-speakers ../data/cortico/project_231_speakers.json
```

Needs `ADMIN_DATABASE_URL`. Expected: `Loaded speakers for 908 highlights (0 in the file aren't
loaded); every tester's views are rebuilt.` Deck cards then show the speaker before the
conversation title after a reload; a re-run replaces the stored values.

## 4. Embed the highlights: `admin.py embed-highlights` (Ask first: paid OpenAI call)

Needs: `ADMIN_DATABASE_URL`, and `OPENAI_API_KEY` and `OPENAI_BASE_URL` exported in your
terminal or readable from `../backend/.env` as for the local app.

Estimate (no call):

```
cd backend && .venv/bin/python scripts/admin.py embed-highlights
```

Expected: a token estimate for about 900 highlights, well under $0.01. Then the paid run:

```
cd backend && .venv/bin/python scripts/admin.py embed-highlights --confirm
```

Expected: the vectors are written to `cortico.embedding_blob`. If the backend is already
running (a re-embed later on), redeploy it afterwards so it reloads them (see "Ongoing").

## 5. Vercel project for the frontend (Ask first: creates a public URL)

Needs: a Vercel account and Node. The Vercel CLI deploys the local `frontend/` folder; no git
push is involved.

```
cd frontend && npx vercel link
```

Answer the prompts: your scope, a new project (for example `tagging`). Vercel detects Vite
(build `npm run build`, output `dist`). `frontend/.vercel/` holds the link and is gitignored.

```
cd frontend && npx vercel deploy --prod
```

Expected: a production URL. Note the production domain, `<vercel-domain>` (for example
`tagging-xyz.vercel.app`; see the project's "Domains" page). This first build still points at
`http://localhost:8010`, because `VITE_API_BASE` isn't set yet; step 8 fixes that.

## 6. Allow the Vercel domain (Ask first: a pull request to `main`)

Add the domain to `hosted.allowed_origins` in `backend/config.yaml`, keeping the local origin,
and update the test that pins the list (`tests/test_hosted_config.py`). Merge it to `main`
before step 7, because Render builds the backend from `main`:

```
allowed_origins: ["http://localhost:5176", "https://<vercel-domain>"]
```

## 7. Create the backend on Render (Ask first: a paid service; deploys)

Needs: a Render account (sign up with GitHub) with access to `mdetwiller/tagging`, and a payment
method for the instance.

Generate the session secret in your own terminal and keep it in your password manager. Hosted
startup refuses a secret shorter than 32 characters:

```
openssl rand -hex 32
```

In the Render dashboard, choose "New", then "Web Service", connect `mdetwiller/tagging`, and
fill in:

| Field | Value |
|---|---|
| Name | `tagging-api` (the URL becomes `https://tagging-api.onrender.com`, or with a suffix if the name is taken) |
| Language / runtime | Docker |
| Branch | `main` |
| Region | Virginia (US East), next to the Supabase project in `us-east-1` |
| Root directory | `backend` |
| Dockerfile path | `./Dockerfile` |
| Instance type | Starter (the smallest paid instance). **Not Free**: a free instance stops after about 15 idle minutes, which kills running Jev jobs. |
| Instances | 1. **Never more than 1**, and no autoscaling, because Jev runs live inside the process (run threads, cancel events and per-tester locks are in memory). |
| Health check path (Advanced) | `/health` |
| Auto-deploy (Advanced) | Off. Deploy by hand ("Manual Deploy", "Deploy latest commit"), so every deploy is a decision. |

Environment variables (paste the secret values into Render's fields directly; never write them
to a file in the repository):

| Key | Value |
|---|---|
| `PORT` | `8010` (the port the image listens on; Render routes HTTPS to it) |
| `FORWARDED_ALLOW_IPS` | `*` |
| `DATABASE_URL` | the app role's URL from step 2: `postgresql+psycopg://tagging_app.<project-ref>:<APP_DB_PASSWORD>@<pooler-host>:5432/postgres?sslmode=require` |
| `SESSION_SECRET` | the 64 hex characters from above |
| `TYPESAFE_API_KEY` | your TypeSafe key |
| `OPENAI_API_KEY` | your OpenAI key |
| `OPENAI_BASE_URL` | your OpenAI base URL |

`FORWARDED_ALLOW_IPS=*` lets uvicorn take the client IP from Render's proxy's
`X-Forwarded-For`; without it every tester shares one login rate-limit bucket. A client can
prepend its own address to that header, so the wrong-code limit slows guessing but doesn't
stop a determined guesser; the 12-character codes are what keep guessing impractical.

Create the service. Render builds the image from `backend/Dockerfile` (the image holds no
`.env` and no data, `backend/.dockerignore`) and starts it. Expected: the deploy log ends with
the service "Live", and:

```
curl -s https://<render-domain>/health
```

Expected: `{"ok":true,"hosted":true}`. If the deploy fails, the service's "Logs" tab names the
cause, for example a missing or short `SESSION_SECRET` or a refused database sign-in. The log
never contains the secret values.

## 8. Point the frontend at the backend (Ask first: redeploys production)

`VITE_API_BASE` is read at build time, so set it and rebuild. It is not a secret.

```
cd frontend && npx vercel env add VITE_API_BASE production
```

At the prompt, enter `https://<render-domain>` (no trailing slash).

```
cd frontend && npx vercel deploy --prod
```

Expected: `https://<vercel-domain>` shows the access code screen (the frontend's `GET /health`
says hosted). If the browser console shows a CORS error, the `allowed_origins` entry in step 6
doesn't match `https://<vercel-domain>` exactly, or the running backend was built before that
commit reached `main`.

## 9. Add testers: `admin.py add-tester` (Ask first: paid OpenAI call; the code goes to a person)

Needs: `ADMIN_DATABASE_URL` set in your terminal (as for `load-cortico`), the OpenAI keys as in
step 4 (found the same way, nothing to set), and a codebook file. Run it with the `backend/.venv`
that has `psycopg` installed (`pip install -r requirements.txt` adds it).

Which codebook: the project 231 testers start from the 10-topic codebook
`data/topics/2026-12-07-project-231-10/topic_codebook.json` (Tester A's workspace records it as
`topic_codebook.json`). `data/` is gitignored, so it exists only in the main checkout; from a
worktree, give the main checkout's absolute path. Run once per tester, changing the label:

```
cd backend && .venv/bin/python scripts/admin.py add-tester --label "Tester B" --codebook ../data/topics/2026-12-07-project-231-10/topic_codebook.json
```

For a Codestormer codebook instead, pass `--codebook ../../Codestormer/data/reconciled/reconciled_codebook.json`.

Optional: `--marks <file>` (a JSON list of `{"highlight_id": <id>}`, facilitator turns preset in
the workspace), `--no-embed` (skip the code embedding; run `embed-codes --label` later, because
Find more returns 409 until the codes are embedded).

Expected, in order:

1. `Tester 'Tester B' is in schema t_tester_b.` The schema name is `t_` plus the label in
   lower case, with each run of other characters as one underscore; a label (or one that maps to the same schema) already in use is refused.
2. `Access code (shown once; only its hash is kept): <12 characters>`. Copy it now: it can't be
   shown again.
3. The code-embedding estimate (a few thousand tokens, a fraction of a cent) and the embedding.
   The code is printed before the embedding, so a failed embed loses nothing; recover with
   `embed-codes --label "Tester B"`.

No backend restart or deploy is needed: the backend loads a new tester's code vectors the first
time that tester needs them. All testers share one database pool, capped below the Supabase
pooler's limit (see `EMAXCONNSESSION` under "Ongoing"), so more testers never open more
connections; at most, pages slow down while several testers run Jev at once.

Hand each code to its tester privately (a direct message or in person, never a shared
channel), with the URL `https://tagging-alpha.vercel.app`. Codes are not recoverable: a lost
code needs `new-code`, and a tester who should stop needs `disable-tester` (see "Ongoing").

## 10. End-to-end check on the live URLs (Ask first: paid Jev run)

1. Add two throwaway testers as in step 9, for example `--label "Check A"` and
   `--label "Check B"`.
2. Sign in as Check A at `https://<vercel-domain>`; give a few verdicts.
3. Sign in as Check B in a private window; confirm Check A's verdicts are not visible.
4. As Check B, run "Run sample" for one code (100 highlights, about 100 Jev requests, one
   code) and wait for it to finish.
5. As Check B, download the export (the JSON export) and confirm it holds Check B's verdicts
   only.
6. Check the combined view: `cd backend && .venv/bin/python scripts/admin.py export-judgments --out /tmp/check-judgments.csv`
   lists both testers' verdicts under their labels.
7. Disable both:

```
cd backend && .venv/bin/python scripts/admin.py disable-tester --label "Check A"
```

```
cd backend && .venv/bin/python scripts/admin.py disable-tester --label "Check B"
```

Expected: both stop signing in, and their next request gets 401. Their rows stay (testers are
never deleted) and still appear in `admin.all_judgments`; filter them out by label when you
analyse.

## Ongoing

| Task | Command | Notes |
|---|---|---|
| See each tester's progress and active time | `cd backend && .venv/bin/python scripts/admin.py usage` (`--sessions N` lists the N most recent sessions per tester, 10 by default; `0` for none) | Per tester: highlight-code pairs judged, last verdict, codes complete out of the current codebook's active codes, when every code was finished (the newest completion, while all stay complete), active time, sessions and last seen, Jev runs and notes. Times print in this machine's time zone. Active time comes from `activity_ping` rows the frontend sends about once a minute while the tab is visible and was used in the last 2 minutes; pings more than `activity.session_gap_minutes` (30) apart start a new session. It counts only from the deploy that added the pings. |
| Export everyone's verdicts | `cd backend && .venv/bin/python scripts/admin.py export-judgments --out <file.csv>` | Rebuilds `admin.all_judgments` first, prints the row count. Keep the file out of the repository. |
| A tester lost their code | `cd backend && .venv/bin/python scripts/admin.py new-code --label "<tester name>"` | Prints a new code. The old code stops signing in, but **sign-ins already made stay valid** until their token expires (`hosted.token_ttl_hours`, 720). |
| A code leaked | `cd backend && .venv/bin/python scripts/admin.py disable-tester --label "<tester name>"` | Ends every sign-in for that tester at the next request. Add a new tester if they should continue. |
| Re-embed a tester's stale codes (Ask first: paid) | `cd backend && .venv/bin/python scripts/admin.py embed-codes --label "<tester name>"` | Then redeploy the backend. |
| After `embed-highlights` or `embed-codes` | Restart: Render dashboard, the service, "Manual Deploy", "Restart service" (Ask first) | The backend caches vectors in memory and reloads them only on start. |
| After a schema change (new table or column in the code) | `cd backend && .venv/bin/python scripts/admin.py migrate` | `create_all` in every tester schema; it only adds missing tables. A new or changed column on an existing table needs a migration plan first (CLAUDE.md §3). Deploy the new image after. |
| Logs show `EMAXCONNSESSION max clients reached` | Wait a minute and retry; if it repeats, lower `hosted.pool_size` / `hosted.pool_max_overflow` in `backend/config.yaml` and redeploy | Supabase's session pooler allows 15 clients in all. The backend uses one pool of at most `pool_size + pool_max_overflow` (8 + 4), which leaves room for `admin.py`. During a deploy the old instance briefly holds its connections too. |
| Tester views look wrong | `cd backend && .venv/bin/python scripts/admin.py rebuild-views` | Rebuilds each tester's Cortico views and `admin.all_judgments`. |
| Ship a code change (Ask first: deploys) | Merge to `main`, then Render dashboard, "Manual Deploy", "Deploy latest commit" | A frontend change: `cd frontend && npx vercel deploy --prod`. |

## What it costs

| Item | Cost |
|---|---|
| Supabase | Free tier: 500 MB of database, pauses after a week idle. Pro (about $25 a month) if the data outgrows 500 MB or the project must not pause. |
| Render web service, Starter, 1 instance | Listed at about $7 a month while the service runs (check the plan picker); a suspended service isn't billed for compute. |
| Vercel hobby | Free. |
| OpenAI embeddings (`text-embedding-3-small`) | `embed-highlights`: well under $0.01 once. `add-tester` and `embed-codes`: a few thousand tokens each, a fraction of a cent. An edit's automatic re-embed: a few hundred tokens. |
| OpenAI drift drafts | Per tester, capped by `drift.daily_token_cap` per day (CLAUDE.md §4). |
| Jev (TypeSafe) | Per run, as in CLAUDE.md §4 and the README's "Jev cost and behaviour": a hosted sample run is 100 requests (`hosted.sample_size`); a bulk run is one request per unjudged highlight in the tester's set (about 600). Testers start runs themselves; there is no cap across testers. No TypeSafe price is recorded. |

## Rollback / stop

- **Stop testers:** run `disable-tester --label "<tester name>"` for each tester. Their sign-ins
  end at the next request; their data stays.
- **Stop the backend:** Render dashboard, the service, "Settings", "Suspend Web Service"
  (Ask first). It stops serving and stops compute billing; "Resume Web Service" brings it back
  with the same settings. "Delete Web Service" removes it (Ask first); the database is
  unaffected.
- **Roll back a bad deploy:** Render dashboard, the service, "Events", pick the previous
  successful deploy and choose "Rollback" (Ask first).
- **Frontend:** `cd frontend && npx vercel rollback` returns production to the previous build
  (Ask first); `npx vercel project rm <project>` removes it.
- **Data stays in Supabase** through all of the above. Before deleting the Supabase project
  (Ask first, irreversible), run `export-judgments` and keep the CSV.
