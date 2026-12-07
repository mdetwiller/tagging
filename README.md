# Tagging prototype

Applies Codestormer's reconciled codebook to Cortico highlights: Jev proposes tags, the
researcher judges them in bulk. Design: `plan/design.md`. Plans: `plan/milestone-1-plan.md`,
`plan/milestone-2-plan.md`.

The Cortico snapshot `../acp_pipeline_snapshot.db` is opened read-only. Everything this app
writes goes to `db/tagging.db` (override with `TAGGING_DB_PATH`) and `data/embeddings/`
(override with `TAGGING_EMBEDDINGS_DIR`). All settings are in `backend/config.yaml`.

## Setup

```
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cd frontend && npm install
```

Keys are read by variable name, never committed or printed:
- `TYPESAFE_API_KEY` (Jev): the environment, else `Tagging/.env` (see `.env.example`), else
  `../Codestormer/.env`.
- `OPENAI_API_KEY`, `OPENAI_BASE_URL` (embeddings): the environment, else `../backend/.env`
  (Notes in the Margin's).

## Run

```
cd backend && .venv/bin/uvicorn app.main:app --port 8010
cd frontend && npm run dev
```

Then open http://localhost:5176. `GET http://localhost:8010/health` returns `{"ok":true}`.
Ports are fixed: backend 8010, frontend 5176 (`strictPort`; CORS allows only
`http://localhost:5176`, and `frontend/src/lib/api.ts` hard-codes `BASE`). Don't use
`--reload`; stop the backend by port (`lsof -ti tcp:8010 -sTCP:LISTEN | xargs kill`).

## Hosted mode

The same app can run online for several testers, each in a private workspace opened with an
access code: Supabase Postgres, one backend container on AWS Lightsail and the frontend on
Vercel. With `DATABASE_URL` unset the app stays local as described here. The researcher sets
up the database, loads the highlights and adds testers with `backend/scripts/admin.py`
(`--help` lists the commands). The full deploy, the costs and how to stop it are in
`plan/hosted/runbook.md`; the design is `plan/hosted/design.md`.

## First use

### Preparing the app (researcher)

The researcher tools sit behind the quiet "Researcher setup" link at the bottom of the
sidebar (it opens by itself only when there is no codebook yet):

1. Import a codebook: Codestormer's `reconciled_codebook.json`, or a topic codebook written by
   `scripts/suggest_topics.py`. Codes with an empty definition are flagged. Re-importing
   creates a new codebook; the older one stays active and "current" is the newest by id.
   Judgments don't carry over: when the current codebook has any, choosing a file first asks
   you to confirm with "Import anyway" or "Cancel". The export covers only the current
   codebook and lists older ones with their coding counts in `x_tagging.earlier_codebooks`.
2. Embed the highlights. This is a paid OpenAI call (`text-embedding-3-small`, about 1.02M
   tokens, about $0.02) behind an estimate and a confirm step (`POST /embeddings` needs
   `{"confirm": true}`). After that, a renamed, redefined or new code's query is re-embedded
   automatically.

The same panel shows the drift tokens used today and "Show Getting started", which reopens
the tester's first screen.

### Testing (tester)

1. **Getting started.** On a codebook with no verdicts and no sample yet, the main area lists
   the topics with their one-line definitions. "Delete" retires a topic (nothing is deleted)
   and "Undo" brings it back while you stay on the page; "+ Add topic" adds one with a name
   and definition.
2. **Run sample.** "Run sample (200 highlights)" asks Jev about 200 random highlights
   (`search.sample_size`) against every active topic. Getting started then closes and you
   pick a code from the list in the sidebar; the run's progress shows under "Search runs".
3. **Judge cards.** A code's page shows one highlight at a time. Answer Yes, Edge case (it
   belongs, but only just) or No, or press Y / E / N; ☆ (S) stars a best example and F marks
   a facilitator turn. Jev's score shows only after your verdict. "Find more for this code"
   and "Rerun sample" in the header add more highlights for that code.
4. **Check for drift.** Every 10 cards the deck pauses and offers "Check for drift" (it is
   also the filled button in the header). If your verdicts disagree with Jev, it drafts a
   proposed change to the code (a paid OpenAI call); you can "Test with Jev", then "Accept
   selected" or "Dismiss". See Drift proposals below.
5. **Tag all highlights.** The five dots in the code list fill as you judge; when they are
   full the code is Ready and "Tag all highlights" asks Jev about that code for every
   unjudged highlight (a paid run; "Cancel" stops it and "Resume" continues it).
6. **Spot-check.** A tagged code's page lists a few highlights from each score band, plus some
   below the threshold. Judge at least one in each band and one below the threshold.
7. **Mark complete.** "Mark complete" records the spot-check and moves the code to Finished.
   A later verdict that overturns Jev's bulk call counts as a correction; at 5 corrections the
   code shows an amber flag. "N corrections waiting" under the list opens one line per finished
   code with corrections ("Civic life · 3"); clicking a line opens that code's corrections in
   its header, where you rejudge them.

Editing a code's name, definition or rules (in its header, or by accepting a proposal) puts a
tagged code back to Reviewing and marks its bulk tags out of date. "Retire" in the code list
retires the selected code. The codebook-versions panel, the batch actions bar and the child
and move controls are no longer in the UI; their backend routes (`/codebook_versions`, ...)
remain.

Two marks on a review row:
- "Facilitator" marks the highlight as a facilitator turn for every code: it leaves every
  review, future sample runs and Find more, agreement, drift and "Test with Jev", and is never
  one of Jev's examples. Its judgments are kept. "Undo" appears in its place right after, and
  "Facilitator turns (N)" at the bottom of each review un-marks it later (`POST /facilitator`).
- ☆ stars the highlight as a good example of the code: it also accepts it, and Jev always sees
  it as one that fits. A code holds at most 5 stars (`jev.max_starred_examples`); a sixth is
  refused until you unstar one. Unstarring keeps the accept; rejecting it removes the star
  (`POST /stars`).
The export lists each code's `starred_highlight_ids` and the `facilitator_turns`.

Each code family (a top-level code) has a notepad, "Possibly missing codes", for codes that
seem to be missing from it. Open it under the parent with "Notes" in the code list (a dot
marks a family with a note), or with "Family notes: <parent>" above a code's review; both
edit the same note (`GET`/`PUT /codes/{id}/note`). Each changed save adds a `family_note`
row and the newest wins, so earlier versions are kept. A save names the version it was based
on (`base_updated_at`); if the note changed elsewhere since, it returns 409 and the page
offers "Load latest". Unsaved text is kept as a draft in the browser's localStorage and
restored when the note is reopened. The export carries the current non-empty notes in
`x_tagging.family_notes`.

## Jev cost and behaviour

- Each Jev request judges one highlight against every active code, so a request carries the
  whole codebook (about 4.4k input tokens with 57 codes). `usage.input_tokens` from each
  response is summed into the run's `tokens_used`.
- Measured: one single-code run on the real codebook (57 codes) took 168 requests and 736,054
  input tokens, and found 10 positives. At about 4,400 input tokens per request, a
  200-highlight sample run is about 0.9M input tokens (the old per-code search over all 57
  codes could reach about 11,400 requests).
- No TypeSafe price is recorded anywhere, and there is deliberately no cost warning for Jev.
- Retries: 5 attempts in total (`jev.max_attempts`), backoff from 2 s, on 429, 500, 502,
  503, 504 and network errors (`httpx.TransportError`).
- A request that still fails after its retries is counted in the run's `failed_requests`
  (shown under the run status) and the run moves on to the next highlight. The run fails at
  once on 400, 401 or 403, or after 3 batches in a row in which every request failed.

## Test

```
cd backend && .venv/bin/python -m pytest -q        # 420 tests (1 skipped), about 26 s
cd frontend && npx tsc -b --noEmit && npm run lint && npm run build
```

Tests need no network and no keys. They read the real snapshot (read-only) and write to a
temporary tagging database and embeddings directory that `tests/conftest.py` sets with
`setdefault`, so never export `TAGGING_DB_PATH` or `TAGGING_EMBEDDINGS_DIR` pointing at the
real `db/tagging.db` or `data/embeddings/`. Jev and embedding tests use fake clients. There
are no frontend tests.

## Recorded deviations

- `coding` stores the Cortico `highlight_id` directly; `highlight_share_id` stays null (only
  163 shares exist in the snapshot).
- Jev's Noul answer field, as found in the live probe of 2026-11-13: each question comes back
  as `{"c<code_id>": {"type": "noul", "noul": <0..1>}}`. `parse_noul` in
  `backend/app/services/jev.py` reads `noul` first.
- Mark Not Done sets `highlight_status.status = "not_started"` (Cortico's
  `bulkMarkAsNotDone` sets "Pending").
- Re-importing a codebook leaves older codebooks `ACTIVE`; the current codebook is the newest
  by id.

## Drift proposals

When you press "Check for drift" (in the code header, or on the deck's pause card every 10
cards), the page asks for a drift proposal (`POST /codes/{id}/drift`); leaving a code never
drafts one. If
the code has at least one disagreement (a highlight whose latest human judgment differs from
its latest AI call at the current threshold) and no open proposal, this is one paid OpenAI
call (`drift.model` in `backend/config.yaml`) with no cost warning. It is refused when
today's proposal tokens plus the estimate would exceed `drift.daily_token_cap` (500,000);
the sidebar shows "Drift tokens today: x of 500,000", and a refusal shows as one line in the
code's review.

A code with an open (`suggested`) proposal is marked "proposal" in the code list. Its review
shows the proposal under the family notes:

- The rationale, and "Based on N disagreements", which outlines those highlights in the
  review and scrolls to the first one.
- Each changed part (name, definition, threshold, and the include/exclude rules as one part)
  with its current value beside the proposed one, a checkbox (ticked by default) and an
  editable field. Rules are edited one per line; a list may be cleared.
- "Test with Jev" scores the proposal against every highlight you judged for the code (one
  Jev request per highlight, no cost warning; 409 while a search run is running) and shows
  n, percent match and kappa for the current and the proposed question. A threshold-only
  proposal asks one question per highlight and compares it with both thresholds.
- A part changed on the code since the draft is marked "changed since drafted", with a
  warning that accepting it will be refused; dismiss and end a new session to redraft.
- "Accept selected" applies the ticked parts (your edits win) through the same code edits
  as the code list, so a name or definition change makes the code's query stale until you
  re-embed. "Dismiss" closes the proposal.

"Proposal history" (collapsed) lists earlier proposals with their status. The newest
accepted one has "Roll back", whose confirm lists each part it restores. It is refused (409)
when a field it changed has been edited since, or while a proposal of the code is being
scored. Each OpenAI call times out after `drift.timeout_seconds` (120).

When the drafted include or exclude rules have more than one line, a second OpenAI call merges
each list into a single line before the proposal is shown (`drift.merge_rules`, on by
default). If that call fails, you see the unmerged rules instead.

## Topic codebook pipeline

`backend/scripts/suggest_topics.py` suggests a topic codebook: 10 to 20 broad, descriptive
topics (what people talk about), from which a thematic codebook is derived later.

1. A read pass sends every snapshot highlight (except facilitator-marked ones) to
   `topics.read_model` in batches, each with the speaker turn just before and after it, and
   no project or speaker names. The model gives each highlight 1 to 3 topic labels taken
   from the highlight only.
2. A merge pass has `topics.merge_model` group the labels into topics, in stages when there
   are more than `topics.merge_chunk_labels`. Each topic is one subject with a single-noun-phrase
   name; a final answer whose names join two subjects ("and", "&", "/", "+", commas) is
   retried once, and any still joined are listed as warnings. Labels that only restate a guide question are
   dropped. The run stops if the result is outside `min_topics`..`max_topics`.
3. Each topic gets its highlights, per-project counts and 3 example highlights (one per
   conversation), which become its exemplars on import.

```
cd backend
.venv/bin/python scripts/suggest_topics.py --write-questions questions.txt   # edit the guide questions
.venv/bin/python scripts/suggest_topics.py --dry-run --questions questions.txt
.venv/bin/python scripts/suggest_topics.py --probe                           # paid, tiny
.venv/bin/python scripts/suggest_topics.py --questions questions.txt         # paid, full run
```

Output goes to `data/topics/<run-id>/` (`labels.json`, `merge.json`, `run.json`,
`topic_codebook.json`). Import `topic_codebook.json` through the setup panel's upload. It
becomes the current codebook, so export the thematic codebook first. Review topics in the
code list (keep, edit or retire) and tune them with sample and find-more runs like any code.
