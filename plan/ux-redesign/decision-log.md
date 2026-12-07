# UX redesign notes

Working notes for a UX redesign of the Tagging app, started 2026-12-05. Each flow is listed
in rank order (most common or critical first) with the researcher's feedback from real use
and the issues found in a survey of the code and specs. Decisions from the redesign
conversation go in the last section as they are made.

## Flows, feedback and flags

### 1. Review a code and give verdicts
- Feedback: none yet.
- Flags: no keyboard shortcuts for accept, reject or star. Switching codes loses the session
  count, the selection, the spot-check, the facilitator undo lines and the outlier view.

### 2. Move between codes in the code list
- Feedback: none yet.
- Flags: with no codebook the main pane says only "Select a code". A selected code that
  disappears after a re-import silently falls back to "Select a code".

### 3. Batch actions on selected rows (BulkBar)
- Feedback: barely used. After signing off on bulk tagging and reviewing a few codes, the
  researcher clicked "Mark complete" with "Hide complete" on to make
  the code disappear from the list, and used that to track progress.
- Flags: status options are raw snake_case values beside Title Case buttons; "Mark Not Done"
  duplicates the `not_started` option.

### 4. Session end, drift check and proposal review
- Feedback:
  - A proposal is wanted only when "Done reviewing" is clicked, not on leaving the code.
  - Clicking away must not lose review progress. "Done reviewing" should be the only thing
    that resets "N judged this session".
  - "Based on N disagreements" autoscrolls down the page, which is confusing. The
    disagreements should show right below it, in the proposal panel.
- Flags:
  - Session end is asymmetric today: "Done reviewing" fires a paid drift call after 1
    judgment, while leaving needs at least 5 (`ReviewPane.tsx:12,158`). Closing or
    reloading the tab never ends a session.
  - "Show outliers" includes "Newly wrong", which is wider than the glossary's definition
    of an outlier.
  - Outlier rejudging and the bulk-run exception to session end are not in `design.md`.
  - The drift prompt is written for topic codebooks only (`design.md:190`) but is used for
    Codestormer thematic codebooks too.
  - "Re-scoring only on a button" (`design.md:130`) has drifted: accepting a proposal starts
    a paid sample rerun automatically (`design.md:66`).

### 5. Find more, and rerun the sample for one code
- Feedback: when there is no sample, show a "Run sample" button in place of the disabled
  "Rerun sample for this code".
- Flags: run labels name codes by id for find-more and rerun but by name for bulk runs.

### 6. Sample run across all codes
- Feedback: unclear whether the whole sample has to be rerun every time embeddings are
  updated.
- Flags: if the runs overview fails to load, the button stays disabled with only the general
  "Could not reach the backend" banner to explain why.
- Fact for the redesign: a sample run needs no embeddings; only Find more does
  (`CLAUDE.md`, section 4). Updating embeddings never requires a new sample.

### 7. Highlight marks: stars and facilitator turns
- Feedback: none yet.
- Flags: the facilitator undo line is lost on navigation. `design.md:107` mentions "the 10
  recent accepts", but `design.md:41` and the code use 3 (`MAX_HUMAN_EXAMPLES`).

### 8. Bulk tagging: unlock, Tag all highlights, cancel and resume
- Feedback: none yet (the researcher did sign off on bulk tagging for codes; see flow 3).
- Flags: no cost confirm in the UI, which matches the spec but not the README. Cancel has no
  confirm.

### 9. Bulk view: spot-check, mark complete, reopen
- Feedback: hard to move between the Bulk view, the Found list and the Random sample list by
  scrolling; the cognitive load felt high.
- Flags: Reopen has no confirm. The spot-check is lost on remount.

### 10. Corrections flag, corrections list, dismiss
- Feedback: the researcher started avoiding the corrections flag on other codes (the flag a
  code shows while you are working in a different code), for fear that acting on it would
  mean revising the definition and then running bulk tagging again. When they did use it,
  returning to review where they were diverging was helpful, above all for clarifying vague
  codes.
- Flags: the corrections list renders only inside the Bulk view, so clicking the flag while
  the bulk state is running, locked or ready shows nothing (`ReviewPane.tsx:503`).

### 11. Export
- Feedback: none yet.
- Flags: no in-app success or error state; the link shows with no codebook and then opens a
  raw 404.

### 12–14. Edit, move or retire a code; add a code or child; family notes
- Feedback: with the topic codebook, the researcher worked only at the parent level. Adding
  child codes and moving codes were not needed, but potential child codes were kept in notes.
- Flags:
  - The code editor checks only that the threshold is a number, not its range; the proposal
    editor checks the range.
  - Retire and Unretire act with no confirm.
  - "+ code" means both "add a new code" (code list) and "apply a code to this row" (review).
  - Rules cannot be hand-edited anywhere, though `design.md:339`, `GLOSSARY.md` and
    `CLAUDE.md` describe it.

### 15. Codebook versions
- Feedback: not used.
- Flags: restoring a definition counts as a refinement for bulk unlock; the glossary doesn't
  say so.

### 16. Proposal history and rollback
- Feedback: used, when frustrated after revising a code many times.
- Flags: none beyond the 409 cases.

### 17. Import a codebook, including topic codebooks
- Feedback: none yet.
- Flags: the label "Import reconciled JSON" doesn't mention topic codebooks.

### 18. Embeddings
- Feedback: used only when prompted.
- Flags: the setup button reads "Embed highlights" even when only stale code queries need it.

### 19. Topic suggestion script
- Feedback: it would be nice to trigger it from the app instead of the command line.
- Flags: `design.md` doesn't specify this flow.

## Cross-cutting flags

- Glossary vocabulary drifts in the UI: "verdict" and "judgment" side by side; "done" (bulk
  badge, "Bulk tagging done", "Done reviewing") vs "Complete"; "stale" has three meanings
  (query embeddings, bulk results, proposal parts).
- Every load failure shows as "Could not reach the backend", even when it isn't a network
  error.
- The README is stale on drift (rationale shown, merge pass on) and bulk ("Bulk tag" button,
  cost estimate), and its stop command lacks `-sTCP:LISTEN`.
- Dead code: `api.codeRevisions` has no UI caller.
- Open ideas not built (`design.md:210-221`): the model asks one question before drafting; a
  split-or-merge suggestion after 5 revisions.

## Decisions

(Filled in as the redesign questions are answered.)

### What "finished" means for a code (researcher's answer)
- The bulk run has run in alignment with the researcher's understanding of the code.
- Every highlight Jev scored above the threshold counts as tagged by the machine.
  Highlights the researcher reviewed and confirmed by hand are also tagged, but are marked
  as tagged by a human, not the machine, for provenance.
- A finished code gives a visual sense of progress that lowers cognitive load: optionally
  hidden from the list, or another visual cue.
- Note for the builder: provenance already exists in the export (`final_source`, `"human"` or
  `"ai"`); the redesign question is how it shows in the interface.

### Corrections on a finished code (researcher's answer)
- The researcher can keep a code marked finished despite corrections (a human override).
- A finished code with corrections should still surface somewhere, but not as the whole code:
  only the corrected highlights.
- At about 5 corrections the researcher would want to go back and revise the code.
- Proposal (Claude's, to confirm): the corrected highlights of finished codes surface in one
  small list outside the code list, not by unhiding the code. At 5 corrections the code
  itself asks to be revised. Today the flag turns amber at 3 (`bulk.*` corrections setting in
  `backend/config.yaml`), so the threshold would move to 5.
- Fact to make visible: opening or dismissing corrections never forces a rerun; only a name,
  definition or rules edit reopens the code and marks its bulk run out of date. A threshold
  change does neither.
- Decided: that reassurance shows only the first time the corrections flag appears, as a
  one-time tooltip, not as standing text.

### What a visit to a code is for (researcher's answer, after bulk tagging)
- Usually: the header and the Bulk view.
- Final check: the Below threshold list, for anything that should be included but isn't.
- Not mentioned for this stage: Found, Random sample, Facilitator turns.

### What a visit to a code is for (researcher's answer, before bulk tagging)
1. Read the code's definition first. Wanted: the definition shown in the header.
2. Judge the sample's Found and Random sample highlights together, as one set, not as two
   different things. About 10 verdicts gives a sense of where the code is going.
3. With 100% agreement, the researcher got confused about how many agreements unlock bulk
   tagging, remembered "15" and did 5 more. Wanted: the unlock conditions, and whether each
   is met, shown at the top of the page in the header.
4. With agreement too low, click "Done reviewing" to get a revised definition and test it.
- Fact: unlock is 5, not 15 (`bulk.judgments_after_refinement: 5` or `bulk.clean_streak: 5`
  in `backend/config.yaml`). The progress text exists today ("X of N judged since your last
  refinement" / "X of N in a row agree with Jev") but did not register; it sits in the bulk
  panel rather than as a clear condition list.
- Follow-up: the researcher believes about 15 verdicts were needed in practice. The count has
  been 5 since unlock was added (`git log` on `backend/config.yaml`). Likely causes, from
  `services/bulk_unlock.py`: before a code's first refinement only the clean-streak path
  can unlock, and one disagreement anywhere in the newest verdicts restarts the streak; the
  streak also skips highlights with no Jev call. The header should say which path is
  counting and why a count restarted.

### The revise loop (researcher's answer)
- Clicking "Based on N disagreements" should show all the disagreements right below it, in
  one place. Today it scrolls to the first one only, and the others are hard to find.
- A proposal is judged better by its rate of correctness (percent match). Kappa wasn't
  understood: add a tooltip.
- After a test, the researcher read "Newly wrong" and "Still wrong", edited the definition in
  line, and tested again to see if it improved. Sometimes they rejudged highlights instead,
  because their own understanding of the code was evolving.
- Rollback was used out of frustration, not to roll back but to count how many iterations
  had happened. Wanted: a history that highlights the words or lines that changed between
  versions of a code.
- Accepted definitions usually tested and judged well. The difficulty was that the
  researcher was not a fixed point: their understanding moved along with Jev's, and it had to
  settle before Jev could be aligned with it.

### How the researcher's own understanding settled (researcher's answer)
- Across revisions the same highlights were rejudged; Jev's call on them flipped between
  right and wrong as revised proposals were tested.
- After rejudging a few times, the researcher usually leaned broader about what belongs in
  the code.
- When match was too low, they edited the definition themselves, because the highlights Jev
  kept missing were the clearest signals of what they meant by the code. Knowing they felt
  strongly about a highlight sometimes took a few looks; they changed their mind on the same
  highlight more than once.
- Idea: a highlight whose verdict has stopped changing signals that the researcher's own sense
  of the code has stabilized.
- Anti-goal: that signal must be quiet. A loud one would make the researcher avoid rejudging,
  for fear of being seen to go back and forth.
- Fact for the builder: verdict history is already kept (human `coding` rows are never
  deleted), so flips per highlight can be computed without a schema change.

### Stars (researcher's answer)
- Stars were used mostly while looking at the random sample.
- The researcher hesitated to star the highlights Jev missed: they were definitely in the code
  but not its strongest examples (too short, or missing the full context a 100% match has),
  yet they should still be included.
- So a star reads as "best example", and there is no way to say "weak, but include it",
  which is exactly the signal Jev was missing.

### Decided: a three-way verdict (yes / edge case / no), feeding drafted include rules
- Verdicts become yes, edge case or no, instead of yes or no.
- Edge cases go to Jev as boundary examples, separate from starred best examples.
- At "Done reviewing", the proposal can turn the edge cases marked since the last version into
  a drafted include rule, which the researcher accepts or edits in line.
- Considered and not chosen: a separate edge-case mark alone (A), and hand-written rules alone
  (B). C keeps one click during review and puts rule writing where editing already happens.
- Claude's proposal, to confirm: an edge case counts as yes everywhere a verdict is counted
  (final tag, agreement, unlock, corrections, drift disagreements), and the export marks it
  as an edge case so provenance keeps the distinction.
- For the builder: how an edge case is stored (a new verdict status value, or a per-code mark
  like a star) is open. If it needs a new or changed column on an existing table, stop and
  ask the researcher how to migrate (`CLAUDE.md`, section 3).

### Decided: topic suggestion and codebook setup are out of scope
- The researcher's answer: topic suggestion would run once, at the start, before any codebook
  exists. But it is out of scope for this redesign.
- Why: the next step is a test interface preloaded with this data, so every test user starts
  from the same codebook. Users should not build or import their own.
- Consequence (Claude's reading, to confirm): import, topic suggestion and first-time
  embedding are preparation the researcher does once, not flows test users see.

### What the test should show (researcher's answer)
- Whether different people's verdicts converge on the same codes.
- How each person's codes evolve as they work with them.
- How long it takes someone to finish a code, and possibly to bulk tag the whole set of
  highlights.

Implications (Claude's, to confirm):
- Each tester needs their own codes, verdicts, proposals and bulk runs, starting from the same
  preloaded codebook. Today everything is one user (`config.user_id = 101`) in one
  `db/tagging.db`, so testers sharing an instance would overwrite each other's codes.
- Timing needs an activity record (when a code was opened, judged, revised, finished). Today
  only row timestamps exist; they cover verdicts and edits but not time spent looking.
- Cost: a bulk run is about 6.8M Jev input tokens per code for the whole corpus, so bulk
  tagging every code once per tester multiplies quickly.
- This is a second project beside the UX redesign: the redesign changes what one person sees;
  the test setup changes who the data belongs to and what gets measured.

### Decided: the test setup is a separate project, out of scope here
- It will be one shared hosted site. Accounts, per-tester data, timing records, hosting and
  spend limits are planned separately.
- This redesign covers the UX only. It should avoid building in assumptions the hosted test
  would have to undo (for example, more single-user-only state in the browser).

### Proposals from earlier feedback (Claude's, to confirm)
- Batch actions: checkboxes only on request; drop "Update Status" and "Mark Not Done".
- A code with no sample shows "Run sample" where "Rerun sample" would be.
- A definition edit re-embeds the code's query automatically (a fraction of a cent), so Find
  more never blocks and no embeddings prompt appears.
- Hide adding child codes and moving codes; keep family notes.
- Remove the versions panel.
- Proposal history becomes a per-code version history ("version N of this code") with
  changed words highlighted; rollback stays but is no longer the way to count versions.

### How a code is finished after bulk tagging (researcher's answer)
- Used the spot-check, but mainly the paged above-threshold list, hunting for highlights at
  about 0.95, 0.85, 0.75, 0.65, 0.55 and 0.5 to see what was at each level.
- Confident after judging 5 to 10 highlights across the 0.5 to 0.95 range, then checking just
  below the threshold for anything big missing, then "Mark complete".
- Claude's proposal, to confirm: a spot-check stratified by Jev's score replaces both the
  random spot-check and paging. It shows one or two highlights per band (0.95, 0.85, 0.75,
  0.65, 0.55, just above the threshold) and a few just below, with "more from this band" on
  each, beside "Mark complete". The full above-threshold list stays one click away.

### Decided: the page after bulk tagging, and the code list
- Header: the code name, the definition, the latest percent agreement between Jev and the
  researcher, and corrections when there are any.
- The "Bulk tagged: A above, B below" line is undecided: the researcher asked what it means
  before deciding. (A = highlights Jev scored at or above the threshold in the bulk run, which
  count as tagged; B = those below, not tagged.)
- Spot-check by score band, 5 highlights per band, so short ones can be picked out and read
  quickly.
- Progress line ("Judged 7 across 6 bands · checked below threshold") beside "Mark complete":
  approved. It nudges, never gates.
- Code list rows carry too much in one line today (tags over highlights, n, percent, sample
  figures). After bulk tagging, a row shows only the success rate (percent match) and the
  number of tags.
- Each code shows one stage word: Reviewing, Ready, Tagged, Finished, plus "Out of date" when
  the bulk run predates a change.
- A bar at the top of the list: "9 of 18 codes finished".
- Finished codes fold into a collapsed "Finished (N)" group at the bottom.
- A code with 5 corrections comes back up marked "Needs review".

### Decided: approach C, clickable mockups first
- A throwaway prototype of the code list and the review page's stages, to react to before
  the real app changes. Then the phased reshape (approach A).
- Considered: A alone (phased reshape of the current app) and B (rebuilding the frontend from
  scratch). B was ruled out: nothing usable until the end, and no frontend tests.

### Mockup feedback
- Prototype v1: "+ add code" opens a dropdown of codes (not a pop-up); the star sits left of
  Yes on each card; the proposal shows the whole current and proposed definition, never an
  excerpt.
- One verdict control everywhere (☆ · Yes · Edge case · No · F): cards, the proposal's
  disagreements, Newly wrong / Still wrong (which used to say Applies / Doesn't), and the
  Tagged page's band rows.
- Outlier and disagreement rows carry a "You said: …" eyebrow with the researcher's original
  verdict.
- In the proposal, "Test with Jev" is the filled (primary) button; "Accept selected" and
  "Dismiss" are quiet. After a test it reads "Test again" and stays the filled button; Accept
  stays quiet.
- Code list, Tagged rows: the number of tags as a small green pill, followed by the percent
  agreement in grey (for example [412] 86%).
- Every code row gets a count pill, coloured to match its status dot, then percent agreement
  (decided): Reviewing and Ready show progress toward unlock as "3/5" (Ready is always 5/5);
  Tagged and Finished show highlights tagged; Out of date shows highlights tagged before the
  definition changed. A code with no verdicts shows 0 and "—".
- The pills and percentages sit in fixed columns (same left edge for every pill, percentages
  right-aligned, a reserved slot for the amber flag), so the list reads as a table.
- Unlock progress is drawn as five small dots (filled grey for each step toward unlock; all
  five blue when Ready), not as a pill, so progress reads differently from counts. Pills are
  only for tag counts. The dots sit in the pill's column, keeping alignment.
- Highlights are often long (enough for 1 to 2 minutes of playback). On a card the text
  scrolls inside a fixed height, with a "Scroll for the rest of this highlight" hint when it
  overflows. Everywhere else (disagreements, Newly wrong / Still wrong, band rows) the text is
  clamped to two lines with a "more" / "less" toggle, shown only when it is cut off. Clicking
  the text itself also expands and collapses it (not when selecting text).
- On the Tagged page, a score band becomes collapsible once it has at least one verdict: its
  header gains a small caret button (▾ / ▸) that hides or shows the band's highlights, with
  no extra text. Collapsing is manual only (decided: no auto-collapse).
- Tagged page, corrections and drift (decided):
  - "⚑ 2 corrections ▾" in the header opens the corrections in place, each with a "You said:
    … · Jev …" eyebrow and the full verdict control, plus a quiet "Dismiss flag" (verdicts
    stay). A line says looking or dismissing never forces a rerun.
  - "Check for drift" is a quiet button beside "Mark complete" (which stays filled). It opens
    the same proposal panel in the header, drafted from the corrections, with "Test with Jev"
    filled.
  - Above the proposal's buttons: "Accepting a new definition marks this code Out of date:
    you'll bulk tag it again. A threshold-only change does not."
- Header items (agreement, tags, corrections, version, threshold) each stay on one line; the
  row wraps between items, not inside them.
- Cards drop the found / random source tag and the "found and random together" label: the
  sample is one set, so where a highlight came from isn't shown.
- Mockup 1, version 1: every flow looked equally important, which made cognitive load high.
  The page must follow the flow ranking. Version 2 makes judging the current highlight the
  loudest thing, Done reviewing second, context (name, agreement, definition, unlock) quiet,
  and moves Find more, Rerun sample, star, Facilitator and "apply another code" behind ⋯
  menus. The code list uses grey stage words; only "needs review" gets colour.

- Researcher's response to version 2 (via the ranked flows): nothing a tester uses should
  hide behind ⋯. Star, Facilitator, apply another code, Find more, Run sample and Rerun
  sample all stay visible at first glance. Visual weight, not hiding, sets the hierarchy.
- 2026-12-06: the researcher found the sidebar's corrections tray confusing, because it showed
  highlight text and verdict buttons in the sidebar. The tray now lists one line per finished
  code with corrections ("Civic life · 3"); clicking a line opens that code's corrections in
  its header, already expanded and scrolled into view, and judging happens only there.
- 2026-12-06: the researcher asked for the corrections flag and the version link to sit under
  the definition, so a panel opens right under the item that opened it. They moved off the
  header's top line (which keeps agreement, the unlock ring or tagged count, and threshold) to
  their own line below the definition and rules, above the proposal; corrections and versions
  open independently below it, corrections first when both are open.
- 2026-12-06: the researcher saw Family life at 0% agreement from 1 verdict, because the header
  and list counted only verdicts since the last change. Agreement there is now "agreement on
  the current version": every latest verdict, whenever given, against Jev's call under the
  current version (a call made since the last change, or the accepted proposal's test answer
  to its proposed question when the code's name, definition and rules read as that question,
  whatever the threshold), with verdicts whose only call is older left out and
  counted in the hover. The bulk agreement warning keeps the since-the-last-change window.
- 2026-12-06: the researcher asked for the highlight's other codes on every row with the
  verdict control, the same as on deck cards, so another code can be added or removed wherever
  a highlight is judged. The chips are now one shared component used by deck cards, the deck's
  Below threshold list, the Tagged page's band rows and tagged list, the header's corrections,
  and the proposal's disagreements and Newly wrong / Still wrong; GET /proposals/{id}/outliers
  now returns each outlier's other codes. Chip actions never count in the drift session.

## Redesigned flows, ranked (target state, revised 2026-12-06)

The ranking drives visual weight: rank 1 is the loudest thing on screen, lower ranks are
quieter. Nothing a tester uses is hidden behind a ⋯ menu. Status and progress are shown as
small icons whose explanation appears on hover, not as extra lines of text.

### Getting started: once per tester
0. **Shape the topic list, then run the first sample.**
   - Entry: first visit, with the preloaded topic codebook. Success: the tester's own list of
     high-level topics, and a sample run of 200 highlights.
   - Steps: review the topics; delete or add any high-level topics they think are missing;
     then "Run sample (200 highlights)", which stays visible to testers.
   - For the builder: delete is retire (rows are never deleted). Add exists today. Merging
     topics is out of scope for now (decided).

### Core: every visit to a code
1. **Judge highlights (Yes / Edge case / No).**
   - Entry: open a code. Success: the highlight has a verdict; agreement and unlock progress
     update.
   - Steps: read the definition in the header; judge one merged list of sample highlights
     (found and random together, with no source tag).
   - Order: unjudged highlights first. Judged ones stay in the same list below them, not
     dimmed (no fading, decided), and a verdict can be changed at any time.
   - Decided: card-by-card review, one highlight at a time, in a deck below the code's header.
     Cards are for focus, speed and progress, so a card has room for the text, keyboard
     shortcuts, and a visible count of what's left.
   - On each card: Yes / Edge case / No, star, Facilitator, add another code, and remove a code
     that was wrongly applied (the other codes already on the highlight show as removable
     chips).
   - Revisiting a verdict (decided, both): a Back button (and ← key) steps to the previous
     card; a collapsed "Judged (N)" strip under the deck lists each judged highlight's first
     words and verdict, and clicking one brings that card back to the front.
   - Advancing (decided): no single action advances. A verdict, star, add code or remove code
     all stay on the card; an explicit Next (button and → key) sends the card off to the left.
   - Jev's score (decided, option B): hidden until the researcher gives a verdict, then shown
     on the card ("Jev said 0.82"), so verdicts stay independent of Jev, which matters for the
     test's convergence question. Considered: always shown (A), never shown (C).
   - Every 10 cards the deck pauses with a card prompting "Check for drift", with "Keep going"
     beside it.
   - Star already accepts: starring a highlight records a yes and pins it as a best example
     (existing behaviour, `design.md:105-110`), so one click does both.
   - Claude's proposals, to confirm: keys Y / E / N for the verdicts, S star, F Facilitator,
     ← back, → next. When the deck runs out, the card space shows "All 24 judged" with Check
     for drift and Find more beside it.
   - Decided: Next with no verdict skips the card; skipped cards come back at the end of the
     deck.
   - Decided: the proposal opens in the header. The header expands to fit it and the cards
     move down, so judging can continue while the proposal is open.
   - On every row, visible: Yes / Edge case / No, star, Facilitator, apply another code.
   - Leaving the code keeps the session count.
   - Opening a row shows the researcher's own verdict history on that highlight (for example
     yes → no → yes, with the code version each was given under). It is not Jev's agreement
     and not the definition's history. This is the quiet "settled" signal.
2. **Track progress and pick the next code (code list).**
   - Entry: the sidebar. Success: the next code to work on is obvious.
   - Shows: an "N of M codes finished" bar; one small status icon per code (grey dot
     Reviewing, blue dot Ready, green dot Tagged, green check Finished, yellow dot Out of date),
     with the word on hover; Tagged rows add only percent match and number of tags; Finished
     folded at the bottom; a one-line "corrections waiting" tray.
   - Needs review (decided): a small amber flag on the code; hovering it reads "5 corrections".
     It is a finished code with a warning, not a separate stage.
3. **Check for drift → proposal → revise loop.**
   - "Done reviewing" is renamed "Check for drift" (decided).
   - Entry: "Check for drift" only (leaving a code never drafts a proposal), prompted every 10
     cards. Each check is a paid OpenAI call under the daily token cap, and drafts nothing
     when there is no disagreement. Success: a
     proposal accepted, edited and accepted, or dismissed; the session count resets.
   - Steps: proposal appears; "Based on N disagreements" expands all of them in place; edge
     cases since the last version arrive as a drafted include rule; edit in line; Test with
     Jev (percent match is the headline, kappa has a plain tooltip); read Newly wrong and
     Still wrong, rejudge in place; edit and test again; accept or dismiss.
   - A short list of the code's revisions (version number, date, one line on what changed) is
     reachable from the proposal. Not the whole change history at once, which would be
     overwhelming.
   - Branches: daily token cap, parts changed since drafting, another Jev job running, no
     disagreement (nothing drafted).
4. **Reach bulk unlock.**
   - Shown as an icon in the header (for example a ring filling toward 5), not a line of text.
     Success: the icon completes and the code's status becomes Ready.
   - Hovering the icon explains both conditions (5 verdicts since the last version, or 5 in a
     row agreeing with Jev), which one is counting, and why a count restarted. No "why?" link.

### Finishing a code: once per code
5. **Bulk tag the code.**
   - Entry: "Tag all highlights" when Ready. Success: status becomes Tagged.
   - Branches: progress bar with Cancel; Resume after an interruption or gaps; Out of date
     after a name, definition or rules change (threshold changes don't count).
6. **Finish the code (checklist).**
   - Entry: the Tagged page. Success: status becomes Finished; the code folds away and the
     progress bar moves.
   - Header shows "A / total highlights tagged" (decided; for example "412 / 4,847 highlights
     tagged"), in place of "A above, B below".
   - A checklist, not one line of text (decided):
     - ☐ Judge at least 1 highlight in each score band (0.95, 0.85, 0.75, 0.65, 0.55; the
       "just above the threshold" band was removed after the prototype).
     - ☐ Judge at least 1 highlight below the threshold.
     - ☐ Mark complete.
   - Bands are lists, not decks (decided): each band shows all 5 of its highlights at once, so
     short ones can be picked out. Considered: one deck per band.
   - The checklist nudges but never gates. The full above-threshold list is one click away.
     Reopen undoes Finished.
7. **Handle corrections on finished codes.**
   - Entry: the "corrections waiting" tray. Success: each corrected highlight looked at; the
     code stays finished unless the researcher reopens it.
   - A one-time tooltip says looking or dismissing never forces a rerun. At 5 corrections the
     code returns to the list as "Needs review".

### Supporting: occasional, visible but quieter
8. **Find more / Run sample / Rerun sample**, visible in the code's header. "Run sample"
   replaces the disabled rerun when a code has no sample. A definition edit re-embeds
   automatically, so Find more never blocks (to confirm).
9. **Code history.** "Version N of this code" opens the list of revisions, with changed words
   highlighted when one is opened. Rollback lives here and is secondary (decided).
10. **Stars and facilitator marks**, on every row. Star = best example; Facilitator = removed
    from every code.
11. **Family notes**, for possible child codes.
12. **Edit a code in place.** Click the code name, the definition or the threshold in the
    header and it becomes editable text. Retire sits nearby, quieter.
13. **Export.**

### Removed or hidden for testers
- Batch actions (checkbox bar, Update Status, Mark Not Done), the versions panel, adding child
  codes and moving codes, the embeddings prompt (automatic), codebook import and topic
  suggestion (researcher preparation; out of scope).

### Decided in the re-ranking
- The global sample run stays visible: testers shape the topic list first, then run the
  sample of 200 highlights.
- Star stays on the row.
- The Tagged page shows "A / total highlights tagged" (replacing "A above, B below").
- An edge case counts as yes everywhere. It is stored as a yes with an edge-case flag. If the
  flag is a new column on an existing table (`coding`), stop and ask the researcher how to
  migrate before building it (`CLAUDE.md`, section 3).

### Still open
