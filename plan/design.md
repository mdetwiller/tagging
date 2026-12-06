# Tagging prototype: design decisions

Settled in a grilling session on 2026-11-13. Each line is a decision; the plan argues from it.

## What it is

Codestormer's Phase 3, built as its own app. It applies Codestormer's reconciled codebook to
Cortico highlights. Jev proposes tags, the researcher judges them in bulk, and (milestone 2)
each code's tagging prompt improves from those judgments.

## Repo and stack

- `NotesInMarginMemos/Tagging/` is its own git repo, excluded from Notes in the Margin's git
  the way Codestormer is. The `ai-sensemaking-prototype/` clone stays beside the app as
  reference, is gitignored, and is never modified.
- Rebuilt, not forked: Vite + React 19 + TypeScript frontend on port 5176; FastAPI +
  SQLAlchemy backend on port 8010. Cortico's code and prompts may be reused freely (developed
  collaboratively).

## Data

- The snapshot `acp_pipeline_snapshot.db` is opened read-only (`mode=ro&immutable=1`,
  `PRAGMA query_only = ON`), path from config. All writes go to `tagging.db`.
- The unit of tagging is the Cortico `highlight` (4,847 rows, all with `text`). Any highlight
  may be sampled regardless of its Cortico `review_status`. The snapshot's own "ACP Codebook"
  and its 217 codings are ignored.
- Tables mirror Cortico's `codebook`, `code`, `coding`. A coding stores `highlight_id`
  directly and `highlight_share_id` is null (a recorded deviation; only 163 shares exist).
- Human and AI judgments are separate `coding` rows. Rows are never deleted.

## Codebook

- Imported once from Codestormer's reconciled JSON (`{version:1, last_saved, codes:[...]}`,
  5 parents and 52 children now), not the Cortico export, because only the reconciled file
  carries exemplar text. The import flags codes with an empty definition.
- After import this app owns the codebook. Rename, move, definition edit, threshold edit and
  retire each write a revision row first. Re-importing creates a new codebook.
- Codes are never deleted; retiring is a status change.
- Each code has a **definition** (exported; only the user edits it) and **tagging
  instructions** (what Jev sees): definition, include/exclude rules (milestone 2), the newest
  3 human-accepted and 3 human-rejected highlights, and Codestormer exemplars as fixed
  positives.
- Each code's threshold starts at 0.5 and is edited by the user per code, never tuned
  automatically.

## Search runs (Jev)

- Started from a button. No cost warning for Jev.
- One Jev request judges one highlight against every active code, as Noul questions.
- **Sample run** (the sidebar's "Run sample (N highlights)", `POST /runs` with no `code_id`):
  draws `search.sample_size` (200) highlights at random, fresh each run, and judges each
  against every active code. No stop condition and no embeddings needed. A code with fewer
  than 5 positives in the sample (highlights already human-judged for it don't count) is
  flagged "few". The run's highlights are its AI coding rows; it writes no `run_highlight`
  rows. About 4.4k input tokens per request with 57 codes, so a 200-highlight sample is
  about 0.9M input tokens.
- **Find more** (a code's review view, `POST /runs` with `code_id`): walks that code's
  candidates (similarity order, with 20% random highlights mixed in) until Jev finds 10
  highlights at or above the threshold, or 200 tries. Fewer than 5 positives flags the code
  "hard to find". It needs current embeddings. Each run's random picks are fresh.
- The run's kind is stored in its summary (`"kind": "sample" | "find_more"`), and a sample
  run is one whose kind is `"sample"`. Older all-codes runs (no scope code, no kind) are not
  samples; their per-code picks count as find-more rows. Only one run runs at a time.
- A code's current sample is the newest sample run that is not running and has at least one answered highlight for that code; the review and the code list both use it, and a running sample shows only in the run status.
- **Sample rerun** (the review's "Rerun sample for this code", `POST /runs` with `code_id` and `rescore_sample: true`, added 2026-11-30): after a code's definition changes, asks Jev about that code only, under its current definition, rules and examples, on the highlights its current sample answered (less facilitator turns). It is stored as a sample run listing only that code, so it becomes that code's current sample while every other code keeps its own. The researcher's verdicts are untouched; only the AI calls are new, so every sample row and the agreement read the new calls.
- **Automatic rerun after an accepted change** (added 2026-12-02): accepting a proposal that changes the code's name, definition or rules starts that rerun by itself, with no confirm, skipping highlights the researcher has judged (an accepted Jev test already re-asked those). Judged highlights stay in the sample's rows. A threshold-only accept starts nothing, because the stored answers still apply. If another Jev job is running, the accept is saved and the notice says the rerun did not start.
- Candidates are ranked by embedding similarity (`text-embedding-3-small`) between each
  highlight and the code's name, definition and exemplars. Embedding the highlights is a
  one-time paid OpenAI job behind a cost warning (about 1M tokens, about $0.02).
- AI rows are `status="suggested"` with `ai_metadata`.

## Review

- Layout A: code list on the left; the selected code's found highlights on the right, then a
  divider and the random-sample highlights.
- A code's review combines its current sample with every find-more run for it. Each
  highlight is listed once: Found (latest AI probability at or above the threshold, or final
  yes), else Random (the sample's other highlights scored for this code, and find-more random
  picks), else
  Below threshold (find-more similarity picks). Each row shows its source: sample, search or
  random (sample wins).
- Every row has its own accept and reject; checkboxes plus a bulk bar accept or reject many.
- Bulk actions: Apply Code, Remove Code, Update Status, Mark Not Done, accept/reject
  suggestions, rename/move codes. No Assign.
- "+ code" on any row applies a code Jev didn't suggest (Missing cases).
- Final tag: the latest human judgment wins where one exists, otherwise the latest AI
  probability at or above the code's threshold. Agreement per code: percent match and
  Cohen's kappa over highlights with both judgments.
- A review session ends on "Done reviewing", or on leaving the code's view after at least 5
  new judgments. (Milestone 2 hangs the drift check on this.)
  *Superseded by plan/ux-redesign/design.md §5–8b: there is no "Done reviewing" and leaving a code never drafts. A drift proposal is drafted
  only when "Check for drift" is clicked (code header, the deck's pause card or its end card);
  the session is a per-code set of judged highlight ids that only "Check for drift" clears.*
- Codebook versions (table `codebook_version`, never deleted): a named snapshot of the current
  codebook's codes (name, definition, threshold, parent, status) and rules. Restore shows the
  changes first, saves the current state as a `before_restore` version, then writes each
  changed field as a `code_revision` (rules as `code_rules` with source `restore`) and retires
  codes added since. Judgments are untouched; a renamed or redefined code's query goes stale.
  *Superseded by plan/ux-redesign/design.md §5–8b: a renamed or redefined code's query is now re-embedded automatically after the change
  (`embeddings.reembed_after_change`); it stays stale only when that re-embed fails.*
  "+ code" and "+ child" add codes (`code_revision` field `created`).
- Highlight marks (table `highlight_mark`, append-only; the newest row per kind, highlight and
  code is current):
  - **Facilitator turn** ("Facilitator" on a row) applies to every code. The highlight leaves
    every code's review, sample runs, Find more, agreement, drift disagreements and judged
    examples, "Test with Jev", and Jev's human examples. Its judgments are kept and ignored. The
    row is replaced by "#id marked as a facilitator turn. Undo" until the code is left, and each
    review lists all facilitator turns in a collapsed "Facilitator turns (N)" with "Not a
    facilitator turn".
  - **Star** (☆ on a row) is per code. Starring also accepts the highlight (a new applied row,
    unless it is already accepted) and pins it as a "fits" example in the code's Jev
    instructions, after the imported exemplars and not limited by the 10 recent accepts.
    At most `jev.max_starred_examples` (5) stars per code, not counting facilitator turns; a
    sixth returns 409. Unstarring keeps the accept; rejecting a starred highlight unstars it. A facilitator turn
    can't be starred (409), and a star on one is ignored while it is marked.

## Export

One JSON file: `codebook.codes[]` (`id, name, description, parent_id, code_type`),
`codings[]` (every human and AI judgment, with `final`), and an `x_tagging` block (each
code's instructions, threshold, revision history, agreement, current include/exclude `rules`
and `rules_history`, plus `family_notes`: each parent code's current non-empty "possibly
missing codes" note), each code's `starred_highlight_ids`, and `facilitator_turns`
(`highlight_id`, `marked_at`).

## Drift proposals

Settled with the user on 2026-11-13:

- A proposal may change a code's **name, definition, threshold, include rules ("Counts
  when") and exclude rules ("Does not count when")**. Rules live in the append-only
  `code_rules` table (the newest row is current; no row means no rules), because adding a
  column to `code` is off-limits. Jev's instructions list them after the definition, and a
  code with no rules gets byte-identical instructions to before.
- Re-scoring with Jev runs **only on a button** ("Test with Jev"), never automatically.
- OpenAI use is limited by a **daily token cap** (`drift.daily_token_cap: 500000`, input
  plus output tokens, local calendar day), not dollars, because no OpenAI price is recorded.
  A call is refused when today's proposal tokens plus its estimate would exceed the cap.
- A proposal is drafted **only when the session's code has at least one disagreement** (a
  highlight whose latest human judgment differs from its latest AI call at the code's
  threshold).
- *(Retired 2026-11-29, see below.)* A **merge pass** (added 2026-11-16 at the user's request): when the drafted include or
  exclude list has more than one rule, a second OpenAI call merges that list into one line,
  keeping every condition. A list with one rule is left alone. The second call counts toward
  the daily cap and is skipped if it would pass it; if it fails or returns a blank line, the
  unmerged list is kept. The original lists and the second call's prompt and tokens are in
  `ai_metadata.merge`. `drift.merge_rules: false` turns it off.

Model, effort, cap, example limit, the OpenAI timeout (`timeout_seconds: 120`), the threshold
minimum and the redraft count come from the `drift:` block in `backend/config.yaml`.

Behaviour added in the final fix round:

- A suggested proposal reports `stale_parts` (computed when serialized, not stored): the parts
  whose live value no longer matches `base`. The panel marks them "changed since drafted",
  and accepting them is refused (409).
- A threshold-only proposal is scored with one Jev question per highlight; its probability
  is compared with the current threshold for "before" and the proposed one for "after".
- Rolling back is refused (409) while any proposal of the code is being scored, and scoring
  is refused for a retired code.
- The export carries each proposal's model, effort, input and output tokens, disagreements
  and session judgments, but not the prompt.

Known limitations:

- Rules change only through proposals; there is no hand edit of rules yet. The model cannot
  propose clearing a list (an empty list means "unchanged"), but the researcher can clear one
  when accepting.
- Dismissing a proposal while the same disagreement remains means the next session end
  drafts again; only the daily token cap bounds this.
- Every code's proposals are fetched on page load (one request per code).

### Redesign for topic codebooks (settled with the user and built on 2026-11-29)

Proposals under the current prompt were long lists of special cases: no proposal changed a
definition, and each rule list ran to 6–8 conditions (the merge pass only joined them into one
sentence). The terms below are defined in `GLOSSARY.md`.

- **One change type per proposal**, named by the model before it edits: narrow, widen, reframe,
  threshold only, or no change. The type limits the fields, and the server drops any field
  outside it: narrow and widen set the definition and rules; reframe may also rename; threshold
  only sets the threshold; no change sets nothing. The type is stored in `ai_metadata`, shown in
  the panel and exported.
- **Definition first.** The prompt asks for a full definition of 40–60 words, loosely in the
  "Use for … This includes …" pattern. Nothing enforces the length, and the panel shows no word
  count.
- **Rules are a last resort:** at most 2 per list, each under about 25 words and covering a kind
  of highlight. A rule never names another code. A proposal's list replaces the old one; the
  panel shows removed rules struck through.
- **No rationale.** `rationale` is saved as an empty string and not shown. A no-change answer
  keeps a one-sentence reason.
- **No change is stored** as a proposal with status `no_change` and its reason. It is redrafted
  only after at least 5 new verdicts on the code since it was saved (the count of judged
  highlights is stored in `ai_metadata`; `drift.redraft_after_judgments: 5`).
- **Written for topic codebooks only.** The prompt says a highlight can belong to several topics,
  so a topic is not narrowed only because another one fits, and it shows up to 20 of the topic's
  `topic_report.labels`. A thematic version would change two lines: overlap with sibling codes
  becomes something to avoid, and definitions need not follow the "Use for" pattern.
- **"Test with Jev" stays on the highlights the researcher has judged**, because the verdict is
  the baseline. After a test, an **outlier view** lists the still-wrong and newly-wrong
  highlights separately (text, verdict, both probabilities) and counts the fixed and
  still-agreeing ones, from the existing `proposal_score` rows.
- **A threshold change needs at least 3 disagreements** (`drift.min_disagreements_for_threshold`).
  Below that the prompt doesn't offer threshold only, and the server drops any threshold.
- **An accepted test becomes the code's performance** (added 2026-11-29 at the user's request).
  When a proposal with a finished Jev test is accepted exactly as tested (every proposed part, no
  edits), the test's answers are written as AI `coding` rows (`run_id` null, `ai_metadata`
  with `proposal_id` and `source: "proposal_test"`), so the code list's agreement and the review
  use them. A partial or edited accept writes nothing, and the notice says so. A rollback writes
  the test's current-question answers back, except where a newer call has arrived since.
  Proposals accepted before this existed are caught up with `scripts/backfill_test_calls.py`,
  under the same conditions, and only once.
- **Model:** `drift.model: gpt-6.2-sol`, `reasoning_effort: low`. The daily token cap stays.
- **The merge pass and `drift.merge_rules` are retired.** Old proposals keep `ai_metadata.merge`.
- **Open idea, not in scope:** the model asks the researcher one question about the
  disagreements before drafting.
- **Open idea, not in scope** (requested 2026-12-05): after a code has been revised five times,
  offer an option for the AI to suggest splitting the code or merging it with another, for when
  its meaning keeps swinging between wider and narrower. The app has no split or merge today
  (it is done by hand with "+ child", edits and retire), and verdicts belong to one code, so
  new codes would start with no verdicts and a locked bulk unlock. Two shapes were sketched,
  neither chosen: advice only (a panel with each new code's name, definition and fitting
  highlights; the researcher makes the change by hand), or one click (create the new codes,
  retire the old, and sort existing verdicts into them, each moved verdict being the AI's guess
  to review). As of 2026-12-05 Shared cultural life is the nearest code, with 6 name or
  definition edits and 4 accepted proposals.

Prototype check (2026-11-29, `plan/prototypes/drift-prompt/`): the old and new prompts on
`gpt-6.2-sol` (low effort), on Human relationships, Education, Information media and
Conversation (3, 2, 1 and 26 disagreements). The old prompt still wrote 9–12 rules per code on
the new model, so the length comes from the prompt, not the model. The new prompt wrote no rules
for any code. It returned a 51–55 word definition for three codes and a threshold-only change
for Information media, with about 120 output tokens per call instead of about 470. Two things to
watch: the Human relationships draft was labelled narrow but also adds cases, and the
threshold-only change (0.5 to 0.47) was fitted to a single disagreement.

## Bulk tagging (settled with the user on 2026-12-01, built 2026-12-01)

Once the researcher trusts a code, a bulk run asks Jev about that one code for every highlight
in the corpus. The terms below (refinement, clean streak, bulk run, correction, complete) are
defined in `GLOSSARY.md`.

### Unlock

- **Two paths, either one unlocks:**
  - **After a refinement:** 5 distinct highlights judged for the code (✓, ✗ or ☆) after the
    latest refinement, whatever they say (`bulk.judgments_after_refinement: 5`).
  - **Clean streak:** the 5 most recent judged highlights for the code all match Jev's call at
    the code's threshold (✓ where Jev said yes, ✗ where it said no), with no refinement needed
    (`bulk.clean_streak: 5`). A disagreement among them restarts the count. Only judgments after
    the latest name, definition or rules change count (since import if there has been none).
- **Refinement** means accepting, dismissing or rolling back a drift proposal, or the researcher
  editing the code's name, definition or rules. A drift `no_change` answer is not a refinement,
  because the AI made that call. (Rules change only through proposals today.)
- A ☆ counts as a ✓ judgment. Facilitator turns never count.
- Agreement on the post-refinement judgments is shown beside the unlock button, with a warning
  below a config value. It never blocks the unlock.
- Which judgments came after a change is worked out by comparing `coding.created_at` with the
  newest `code_revision` (name or definition), `code_rules` row, or proposal decision; judgments
  carry no definition version.

### The bulk run

- A new run kind, `summary.kind = "bulk"`, with the code in `summary.code_id`. It never becomes
  the code's current sample, so the review doesn't list every highlight it answered.
- **One code per request** (the sample rerun's `only_code_ids` path, about 1,400 input tokens
  each). Measured one-code cost extrapolates to about 4,800 requests and about 6.8M input tokens
  for the whole corpus; no full run has been timed.
- **It skips** facilitator turns and highlights that already have a human verdict for the code,
  because the verdict wins anyway and those highlights are in Jev's examples.
- It writes ordinary AI `coding` rows (`suggested`, `ai_probability`, `run_id`, `ai_metadata`).
  There is no auto-applied status: a call at or above the threshold already counts as a final yes
  through the existing `final` rule, and the newest row wins.
- One Jev job at a time (`_start_lock`, `check_no_jev_job`). **No cost confirm**, matching the
  existing choice of no Jev cost warning.
- **Cancel and Resume.** Rows are committed per highlight. Resume asks only about highlights the
  run has not answered, using the current instructions (each row keeps its own
  `question_instructions_hash`). Resume is refused if the code's name, definition or rules
  changed since the run started; a new bulk run is needed once it unlocks again.
- **Interrupted runs** keep their rows (their calls count like any other) and the code shows
  "Bulk tagging interrupted: 2,130/4,700 highlights reviewed" until it is resumed or rerun.
- **Out of date:** a later name, definition or rules change marks the bulk results stale and
  locks the unlock again until either path is met after that change. A threshold-only change
  doesn't, because the stored probabilities still apply.

### Review and code list

- **Review header:** unlock progress while locked ("Bulk tagging: 3 of 5 judged since your last
  refinement"), then "Tag all highlights" with the agreement and its warning, then a progress
  bar with Cancel and Resume while running.
- **Code list badge:** locked, ready, running, done, interrupted or out of date.
- **Bulk view** in the review: totals (above threshold, below, unanswered) and the
  review counts line (below). An **optional spot-check**, started by the researcher, shows 10
  random highlights above the threshold and 10 within 0.15 below it (both in config). Spot-check
  ✓ and ✗ are ordinary verdicts: they override Jev, count toward agreement, and a ✗ can lead to
  a drift proposal at session end as usual.
  *Superseded by plan/ux-redesign/design.md §5–8b: the Bulk view is gone. A done bulk run shows the Tagged page: a banded spot-check
  (`bulk.spot_check_bands`) plus a below-threshold group, a checklist and "Mark complete".*
- **Find more is disabled** while a code's bulk results are current ("every highlight already
  has a Jev call"), and comes back when they go stale. "Rerun sample for this code" stays.

### Complete

- Stored in a new append-only table, `code_completion` (`code_id`, `action` = `completed` |
  `reopened` | `flag_dismissed`, `note`, `spot_check` summary, `bulk_run_id`, `created_at`); the
  newest row wins. `code.status` stays `ACTIVE`, because `RETIRED` already means "left out of
  everything". No new column on an existing table.
- **Mark complete** needs a finished, current bulk run. The spot-check is optional; when one was
  done, its result is recorded (for example "18 of 20 agreed").
- **A complete code** sorts to the bottom of the code list with a "Complete" badge (a toggle
  hides complete codes), and is left out of all-codes sample runs and find-more requests, so it
  no longer costs tokens. Its chips still show on other codes' review rows.
- **Reopening** is automatic on a name, definition or rules change, and manual with a Reopen
  button. Each writes a `reopened` row.

### Corrections flag

- A **correction** is a human verdict that overturns Jev's latest call for a code that has bulk
  results, in either direction and from any view: the chip × on another code's review row
  (`not_applied` where Jev said yes), "Apply another code" where Jev said no, or a verdict in the
  code's own review.
- The code shows "⚑ N corrections since bulk run" in the code list and its review header,
  counted since the latest of: the bulk run finishing, the code being marked complete, or the
  flag being dismissed. It turns to a warning colour at `bulk.correction_warn_at: 5`. Clicking
  it opens the code's review filtered to the corrected highlights.
- The flag only informs: it doesn't reopen a complete code or start a drift draft. Pressing
  "Done reviewing" in that code's review sends the corrections to drift as disagreements as
  usual.
  *Superseded by plan/ux-redesign/design.md §5–8b: there is no "Done reviewing"; corrections reach drift when "Check for drift" is
  clicked. They show in the Tagged page header and in the sidebar's corrections tray.*
- **Dismiss** writes a `flag_dismissed` row to `code_completion`.

### Export

- `final_source: "human" | "ai"` on the row that decides each final value.
- Per code in `x_tagging.codes[]`:
  - `bulk`: `{run_id, started_at, finished_at, status, stale, answered, failed}`.
  - `completed`: `{at, note, spot_check}`, with no per-highlight change, since the approval is
    for the code.
  - `review_counts` over non-facilitator highlights: `human_applied`, `human_not_applied`,
    `ai_applied` (final yes from Jev with no verdict), `ai_not_applied`, `unanswered`,
    `corrections_since_bulk`. The Bulk view shows the same counts.
    *Superseded by plan/ux-redesign/design.md §5–8b: the Bulk view is gone; the Tagged page and code list show these counts.*

### Deviations from this section

Decisions taken during the build:

- A researcher's own rules edit counts as a refinement.
- A done bulk run with failed or missing answers is done, not interrupted: it shows "{n}
  unanswered" in the Bulk view and the review header, can still be resumed, and can be marked
  complete. Interrupted means cancelled or failed only. (This reverses an earlier build decision.)
  *Superseded by plan/ux-redesign/design.md §5–8b: the gaps now show in the code header of the Tagged page; there is no Bulk view.*
- Marking complete records the run's gaps in the completion's `spot_check` JSON:
  `{shown, judged, agreed, unanswered}`, or `{unanswered}` without a spot-check. The export's
  `completed.spot_check` carries it.
- Find more is refused only while the current bulk run is done with no gaps; with gaps it is
  allowed, and the "every highlight already has a Jev call" title shows only then.
- The export's `bulk.failed` is the current gaps (`total - answered`).
- The unlock's after-a-refinement path counts judgments after the newer of the last refinement
  and the last change, so a version restore that changes only rules (a change, not a
  refinement) locks the code again.
- A name, definition or rules change cancels the code's running bulk run. The state is
  "running" whenever the newest bulk run is running, even if it went stale, so it can still be
  cancelled.
- The corrections baseline uses the run's first finish (`summary.first_finished_at`), so
  resuming a done run with gaps doesn't drop corrections made in between.
- The code list badge for out-of-date results reads "out of date · ready" when the code is
  unlocked again, matching the review header's button.
- The locked header shows whichever unlock path is closer (the refinement path on a tie, and
  only once there has been a refinement).
- Resume reuses the same run row and recounts positives at the current threshold.
- Clicking the corrections flag opens a Corrections list in the Bulk view
  (`GET /codes/{id}/bulk/corrections`), not a filter of the review.
  *Superseded by plan/ux-redesign/design.md §5–8b: the list opens inside the Tagged page's header ("⚑ N corrections ▾").*
- `unlock` returns `refined_at`.
- A sample run is refused when every active code is complete.
- While out of date, the state still returns the old run and its totals.

## Milestones

1. Repo and backend, import, embedding, search runs, review screen and bulk actions,
   codebook edits with revisions, agreement, export.
2. Automatic drift proposals after each session (OpenAI, no warning, daily token cap in
   config), accept/edit/dismiss, re-score with Jev and show agreement before and after,
   roll back.
3. Bulk tagging (built 2026-12-01, merged to main 2026-12-05): unlock, bulk run with cancel and resume, Bulk view and
   spot-check, complete, corrections flag, export additions.

## Keys

`TYPESAFE_API_KEY` in `Tagging/.env`. `OPENAI_API_KEY` / `OPENAI_BASE_URL` read from
`../backend/.env` (Notes in the Margin's), checked by name only, never printed.
