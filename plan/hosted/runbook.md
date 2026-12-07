# Hosted mode: deploy runbook

This runbook puts the Tagging app online for several testers. The database is Supabase
Postgres, the backend is one container on an AWS Lightsail container service, and the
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
  Supabase, Lightsail or Vercel console. Claude checks them by name only (for example
  `test -n "$SESSION_SECRET" && echo set`).
- Commands are one line each. Replace every `<angle bracket>` placeholder. Commands run from
  the Tagging repository root unless they start with `cd`.
- `data/` is gitignored, so a git worktree has no `data/cortico/`. Run the admin script from
  the main checkout (`Tagging/backend`), or pass the highlights file's absolute path.
- Pick one region and use it everywhere (`<region>`, for example `us-east-1`). It must be a
  region that offers both Supabase and Lightsail container services, because every request
  crosses from the container to the database.

## Values you will collect

| Name | Where it comes from | Secret |
|---|---|---|
| `<region>` | Your choice (step 1) | No |
| `<project-ref>` | Supabase project URL, `https://supabase.com/dashboard/project/<project-ref>` | No |
| `<pooler-host>` | Supabase "Connect" dialog, Session pooler, for example `aws-0-<region>.pooler.supabase.com` | No |
| `<db-password>` | Supabase project's database password (the `postgres` user) | Yes |
| `APP_DB_PASSWORD` | `openssl rand -base64 24 \| tr -d '/+='` (step 2) | Yes |
| `SESSION_SECRET` | `openssl rand -hex 32` (step 7) | Yes |
| `TYPESAFE_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL` | Your existing keys | Yes (`OPENAI_BASE_URL` is not, but keep it with the keys) |
| `<vercel-domain>` | Vercel production domain (step 5), for example `tagging-xyz.vercel.app` | No |
| `<lightsail-domain>` | Lightsail public domain (step 7), for example `tagging-api.abc123.<region>.cs.amazonlightsail.com` | No |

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

## 6. Allow the Vercel domain, build and push the image (Ask first: creates the Lightsail service and pushes)

1. Add the domain to `hosted.allowed_origins` in `backend/config.yaml`, keeping the local
   origin, and commit it on the branch:

```
allowed_origins: ["http://localhost:5176", "https://<vercel-domain>"]
```

2. Install the AWS CLI and the Lightsail plugin on macOS, and sign in (`aws configure` or
   `aws sso login`, your choice):

```
brew install awscli && brew install aws/tap/lightsailctl
```

```
aws sts get-caller-identity
```

Expected: your AWS account id. Confirm it is the account you mean to bill.

3. Create the container service: one node, scale 1. **Never raise the scale above 1**,
   because Jev runs live inside the process (run threads, cancel events and per-tester locks
   are in memory). The equivalent on ECS Fargate is desired count 1.

```
aws lightsail create-container-service --region <region> --service-name tagging-api --power micro --scale 1
```

Expected: the service in state `PENDING`, then `READY` after a few minutes
(`aws lightsail get-container-services --region <region> --service-name tagging-api --query 'containerServices[0].state' --output text`).

4. Build the image for Lightsail's architecture (Apple silicon builds arm64 otherwise), from
   a checkout that has the `config.yaml` commit:

```
docker build --platform linux/amd64 -t tagging-api backend
```

```
aws lightsail push-container-image --region <region> --service-name tagging-api --label api --image tagging-api
```

Expected: a line naming the stored image, for example `:tagging-api.api.1`. The image holds
no `.env` and no data (`backend/.dockerignore`).

## 7. Deploy the container (Ask first: deploys)

Generate the session secret in your own terminal and keep it in your password manager. Hosted
startup refuses a secret shorter than 32 characters:

```
openssl rand -hex 32
```

In the Lightsail console, open the `tagging-api` service, "Deployments", "Create deployment":

| Field | Value |
|---|---|
| Container name | `api` |
| Image | the stored image from step 6 (for example `:tagging-api.api.1`) |
| Open ports | `8010`, HTTP |
| Public endpoint | container `api`, port `8010`, health check path `/health` |
| `DATABASE_URL` | the app role's URL from step 2: `postgresql+psycopg://tagging_app.<project-ref>:<APP_DB_PASSWORD>@<pooler-host>:5432/postgres?sslmode=require` |
| `SESSION_SECRET` | the 64 hex characters from above |
| `TYPESAFE_API_KEY` | your TypeSafe key |
| `OPENAI_API_KEY` | your OpenAI key |
| `OPENAI_BASE_URL` | your OpenAI base URL |
| `FORWARDED_ALLOW_IPS` | `*` |

`FORWARDED_ALLOW_IPS=*` lets uvicorn take the client IP from Lightsail's load balancer's
`X-Forwarded-For`. The container is reachable only through that load balancer, so the header
can be trusted; without it every tester shares one login rate-limit bucket (the image's
default, `127.0.0.1`, would show the balancer's address for everyone).

Paste the secret values into the console fields directly; don't write them to a file in the
repository. Lightsail keeps them in the deployment's settings.

Expected: the deployment becomes `ACTIVE`. Get the public domain:

```
aws lightsail get-container-services --region <region> --service-name tagging-api --query 'containerServices[0].url' --output text
```

```
curl -s https://<lightsail-domain>/health
```

Expected: `{"ok":true,"hosted":true}`. If the deployment fails, the container log
(`aws lightsail get-container-log --region <region> --service-name tagging-api --container-name api`)
names the cause, for example a missing or short `SESSION_SECRET` or a refused database
sign-in. The log never contains the secret values.

## 8. Point the frontend at the backend (Ask first: redeploys production)

`VITE_API_BASE` is read at build time, so set it and rebuild. It is not a secret.

```
cd frontend && npx vercel env add VITE_API_BASE production
```

At the prompt, enter `https://<lightsail-domain>` (no trailing slash).

```
cd frontend && npx vercel deploy --prod
```

Expected: `https://<vercel-domain>` shows the access code screen (the frontend's `GET /health`
says hosted). If the browser console shows a CORS error, the `allowed_origins` entry in step 6
doesn't match `https://<vercel-domain>` exactly, or the deployed image predates that commit.

## 9. Add testers: `admin.py add-tester` (Ask first: paid OpenAI call; the code goes to a person)

Needs: `ADMIN_DATABASE_URL`, the OpenAI keys as in step 4, and the Codestormer reconciled
codebook. Run once per tester:

```
cd backend && .venv/bin/python scripts/admin.py add-tester --label "<tester name>" --codebook ../../Codestormer/data/reconciled/reconciled_codebook.json
```

Optional: `--marks <file>` (a JSON list of `{"highlight_id": <id>}`, facilitator turns preset in
the workspace), `--no-embed` (skip the code embedding; run `embed-codes --label` later, because
Find more returns 409 until the codes are embedded).

Expected: the access code, printed **once** (12 characters; only its hash is stored), then the
code-embedding estimate (a few thousand tokens, a fraction of a cent) and the embedding. The code
is printed before the embedding, so a failed embed loses nothing; recover with
`embed-codes --label "<tester name>"`.

Hand each code to its tester privately (a direct message or in person, never a shared
channel), with the URL `https://<vercel-domain>`. Codes are not recoverable: a lost code needs
`new-code` (see "Ongoing").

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
| Export everyone's verdicts | `cd backend && .venv/bin/python scripts/admin.py export-judgments --out <file.csv>` | Rebuilds `admin.all_judgments` first, prints the row count. Keep the file out of the repository. |
| A tester lost their code | `cd backend && .venv/bin/python scripts/admin.py new-code --label "<tester name>"` | Prints a new code. The old code stops signing in, but **sign-ins already made stay valid** until their token expires (`hosted.token_ttl_hours`, 720). |
| A code leaked | `cd backend && .venv/bin/python scripts/admin.py disable-tester --label "<tester name>"` | Ends every sign-in for that tester at the next request. Add a new tester if they should continue. |
| Re-embed a tester's stale codes (Ask first: paid) | `cd backend && .venv/bin/python scripts/admin.py embed-codes --label "<tester name>"` | Then redeploy the backend. |
| After `embed-highlights` or `embed-codes` | Redeploy: Lightsail console, "Deployments", "Modify and redeploy" with the same settings (Ask first) | The backend caches vectors in memory and reloads them only on start. |
| After a schema change (new table or column in the code) | `cd backend && .venv/bin/python scripts/admin.py migrate` | `create_all` in every tester schema; it only adds missing tables. A new or changed column on an existing table needs a migration plan first (CLAUDE.md §3). Deploy the new image after. |
| Tester views look wrong | `cd backend && .venv/bin/python scripts/admin.py rebuild-views` | Rebuilds each tester's Cortico views and `admin.all_judgments`. |
| Ship a code change (Ask first: deploys) | Rebuild and push as in step 6.4, then create a deployment with the new image (step 7's settings) | A frontend change: `cd frontend && npx vercel deploy --prod`. |

## What it costs

| Item | Cost |
|---|---|
| Supabase | Free tier: 500 MB of database, pauses after a week idle. Pro (about $25 a month) if the data outgrows 500 MB or the project must not pause. |
| AWS Lightsail container service, micro, scale 1 | About $10 a month while the service exists, including when it is disabled. |
| Vercel hobby | Free. |
| OpenAI embeddings (`text-embedding-3-small`) | `embed-highlights`: well under $0.01 once. `add-tester` and `embed-codes`: a few thousand tokens each, a fraction of a cent. An edit's automatic re-embed: a few hundred tokens. |
| OpenAI drift drafts | Per tester, capped by `drift.daily_token_cap` per day (CLAUDE.md §4). |
| Jev (TypeSafe) | Per run, as in CLAUDE.md §4 and the README's "Jev cost and behaviour": a hosted sample run is 100 requests (`hosted.sample_size`); a bulk run is one request per unjudged highlight in the tester's set (about 600). Testers start runs themselves; there is no cap across testers. No TypeSafe price is recorded. |

## Rollback / stop

- **Stop testers:** run `disable-tester --label "<tester name>"` for each tester. Their sign-ins
  end at the next request; their data stays.
- **Stop the backend:** `aws lightsail update-container-service --region <region> --service-name tagging-api --is-disabled`
  (Ask first). This stops serving but Lightsail still bills a disabled service. To stop
  billing, delete it: `aws lightsail delete-container-service --region <region> --service-name tagging-api`
  (Ask first; the stored images go with it, the database does not). Re-enable with
  `--no-is-disabled`.
- **Roll back a bad deploy:** Lightsail console, "Deployments", pick the previous deployment
  and redeploy it (Ask first).
- **Frontend:** `cd frontend && npx vercel rollback` returns production to the previous build
  (Ask first); `npx vercel project rm <project>` removes it.
- **Data stays in Supabase** through all of the above. Before deleting the Supabase project
  (Ask first, irreversible), run `export-judgments` and keep the CSV.
