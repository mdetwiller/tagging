# Tagging UX redesign: design

Status: approved through a clickable prototype on 2026-12-06. This document is the spec a
coding agent builds from. `prototype.html` in this folder shows every screen described here,
and `decision-log.md` records how each decision was reached. Where this document and the
prototype disagree, this document wins. Backend support for each item is in
`backend-impact.md`.

## 1. Why

The researcher used the app to refine a topic codebook and found the interface treated every
flow as equally important, which made cognitive load high. They worked code by code, tracked
progress by finishing codes, and struggled most with three things:

- the page made them scroll between sections to find their place;
- the app did things they didn't ask for (drafting a proposal when they left a code, resetting
  their session count, autoscrolling to one disagreement);
- their own understanding of a code moved along with Jev's, and nothing helped it settle.

The next step after this redesign is a hosted test where several testers start from the same
preloaded topic codebook. The test asks whether people's verdicts converge, how each person's
codes evolve, and how long finishing a code takes. The hosted test itself (accounts, per-tester
data, timing records, hosting, spend limits) is a separate project and out of scope here.

## 2. Goals, non-goals, anti-goals

Goals:
- The screen's visual weight follows how often each flow is used (section 4). Judging the
  highlight in front of you is the loudest thing on screen.
- A code's page shows only what its stage needs: Reviewing (judge the sample until bulk tagging
  unlocks) or Tagged (spot-check by score band, then mark complete).
- Progress is visible at a glance: a finished count, a status per code, unlock progress.
- The researcher's verdicts stay independent of Jev (score hidden until a verdict is given).

Non-goals:
- The hosted multi-tester test, accounts, timing instrumentation.
- Topic suggestion from the app, codebook import UI, merging topics.
- Child codes and moving codes (the topic codebook is worked at parent level only).

Anti-goals (would make this a failure even if it works):
- Anything a tester uses hidden behind a ⋯ menu. Hierarchy comes from visual weight, never from
  hiding.
- A loud "you keep changing your mind" signal. The verdict-history signal must stay quiet, or
  testers will avoid rejudging.
- Paid calls a tester didn't ask for. A drift check runs only when "Check for drift" is clicked.
- Losing review progress by navigating away.

## 3. Constraints

All rules in the repo's `CLAUDE.md` still apply. The ones this redesign touches most:
- A new or changed column on an existing table: stop and ask the researcher how to migrate
  before building it. This applies to the edge-case flag (section 5.3).
- Rows in `coding`, `code_revision`, `highlight_mark`, `code_completion` and the other listed
  tables are never deleted; changes are new rows or status changes.
- Settings live in `backend/config.yaml`, never hard-coded.
- Paid calls (Jev runs, drift drafts, proposal scores, embeddings) keep their existing guards.
  Tests never call the network.
- Ports stay 8010 (backend) and 5176 (frontend).
- Build on a branch; never push, open a PR or merge without the researcher asking.

## 4. Flows, ranked (this sets visual weight)

| Rank | Flow | Weight on screen |
|---|---|---|
| 0 | Getting started: shape the topic list, then run the first sample | Once per tester |
| 1 | Judge highlights on a card (Yes / Edge case / No) | Loudest |
| 2 | Track progress and pick the next code (code list) | Always visible, quiet |
| 3 | Check for drift → proposal → test → accept or dismiss | The one filled button in Reviewing |
| 4 | Reach bulk unlock | Small icon, explanation on hover |
| 5 | Bulk tag the code | Once per code |
| 6 | Finish the code (checklist) | The one filled button in Tagged |
| 7 | Handle corrections on finished codes | Small amber flag |
| 8–13 | Find more / Run sample / Rerun sample; code history; stars and facilitator; family notes; edit in place; export | Visible, quiet |

Removed or hidden for testers: the batch actions bar (checkboxes, Update Status, Mark Not
Done), the versions panel, adding child codes and moving codes, the embeddings prompt (it
becomes automatic), codebook import and topic suggestion (researcher preparation).

## 5. Screens

### 5.1 Getting started (prototype tab 1)

- Shown on a tester's first visit, with the preloaded topic codebook.
- Lists the topics with their one-line definitions. Each has Delete (which retires the code;
  rows are never deleted) with Undo. "+ Add topic" adds a new parent-level code.
- Then "Run sample (200 highlights)", the filled button, starts the all-codes sample run.
- After the sample run starts, the tester lands on the code list.

### 5.2 Code list (sidebar, every screen)

- Top: "N of M codes finished" with a progress bar.
- "In progress" group, then a collapsed "Finished (N)" group at the bottom.
- Each row, in fixed columns so every row lines up:
  1. Status dot: grey Reviewing, blue Ready, green Tagged, yellow Out of date. Finished codes
     show a green check instead. Hovering gives the word.
  2. Code name.
  3. A reserved slot for the amber flag (empty unless the code needs review).
  4. Count column:
     - Reviewing: five small dots, one filled (grey) per step toward unlock.
     - Ready: five filled blue dots.
     - Tagged, Finished: a green pill with the number of highlights tagged.
     - Out of date: a yellow pill with the number tagged before the definition changed.
     Hover explains the count ("3 of 5 toward unlocking bulk tagging", "412 highlights tagged").
  5. Percent agreement with Jev, right-aligned, "—" when there are no verdicts.
- Pills are only for counts; progress is only dots.
- Needs review: a finished code with 5 or more corrections shows a small amber flag; hovering
  reads "5 corrections". It stays a finished code (green check), in the Finished group.
- Below Finished: a one-line "N corrections waiting ▸" tray, collapsed by default (N is the
  total). Opened, it lists one line per finished code with corrections, by name, with its count
  ("Civic life · 3"); no highlight text or verdict controls in the sidebar. Clicking a line opens
  that code's page with its header corrections ("⚑ N corrections ▾") already open and scrolled
  into view, where the researcher rejudges them.
- Clicking a name opens that code's page.

### 5.3 A code in Reviewing (prototype tab 2)

Header (quiet, except the one filled button):
- Code name, editable in place on click.
- "80% agreement with Jev" for the latest version.
- Unlock ring: a small ring filling toward 5, with "3 / 5". Hover explains both conditions (5
  verdicts since the last version, or 5 in a row agreeing with Jev), which one is counting, and
  why a count restarted (for example "restarted at #4471: you said No, Jev said Yes"). No
  "why?" link and no extra line of text.
- Threshold, editable in place. The top line holds only agreement, the unlock ring and the
  threshold.
- "Check for drift": the filled button, top right, with "N judged this session" under it.
- Definition, shown in full, editable in place on click.
- On its own line directly below the definition (and below the read-only include / exclude
  rules), above the proposal: "version 4", which opens a short list of revisions (version
  number, date, one line on what changed) right below that line. Opening a version shows the
  changed words highlighted. Rollback lives in this list and is secondary.
- "Find more for this code" and "Rerun sample" as visible, quiet buttons. When the code has no
  sample, "Run sample" takes the place of "Rerun sample" instead of a disabled button.

Deck (below the header):
- "N of M left" above the deck.
- One card at a time. A card shows:
  - the highlight number (no found / random source tag);
  - the highlight text, large, scrolling inside a fixed height, with "Scroll for the rest of
    this highlight ↓" only when it overflows (highlights can run 1 to 2 minutes of speech);
  - the other codes on this highlight as chips with × to remove a wrongly applied code, and
    "+ add code", which opens a dropdown of the codebook's codes (not a browser prompt);
  - one row of controls: ☆ (star), Yes, Edge case, No, F (facilitator);
  - Jev's score, hidden until a verdict is given, then "Jev said 0.82 · tagged".
- Star records a Yes and pins the highlight as a best example in one click (existing
  behaviour). Choosing anything other than Yes clears the star.
- No single action advances. Verdict, star, add or remove code all stay on the card. "Next →"
  (button and → key) sends the card off to the left. "← Back" (button and ← key) steps back.
- Next with no verdict skips the card; skipped cards return at the end of the deck.
- Keys: Y / E / N verdicts, S star, F facilitator, ← back, → next. Keys are ignored while
  typing in an editable field or a dropdown.
- Every 10 cards the deck shows a pause card: "Check for drift" (filled) and "Keep going".
- When every card is judged: "All N judged" with "Check for drift" and "Find more".
- Order: unjudged first. Judged highlights remain reachable; no fading.
- A collapsed "Judged (N)" strip under the deck lists judged highlights (first words and
  verdict). Clicking one brings that card back to the front.
- Opening a card that has verdict history shows the researcher's own past verdicts on it (for
  example yes → no → yes, with the code version of each). Quiet: only visible on the card or
  row, never a count or warning anywhere else.
- The session count ("N judged this session") survives leaving and returning to the code; only
  "Check for drift" resets it. Leaving a code never drafts a proposal.

### 5.4 Check for drift open (prototype tab 3)

- The proposal opens inside the header; the header grows and the deck moves down, so judging
  continues while the proposal is open. "Close" hides it.
- Title: change type (Narrow, Widen, Reframe, Threshold only) and "drafted just now".
- "Based on N disagreements ▾" expands all of them in place (never scrolls the page). Each row:
  text (clamped, expandable), a "You said: Edge case · Jev 0.38" eyebrow directly above the
  verdict control, and the full control (☆ Yes Edge case No F).
- Parts table: Accept tick, Part, Current, Proposed. The definition shows in full on both sides;
  the proposed side highlights added words and is editable in place. When edge cases were
  marked since the last version, an "Include rule (from N edge cases)" row is drafted.
- Buttons: "Test with Jev" is the filled button (it reads "Test again" after a test and stays
  filled); "Accept selected" and "Dismiss" are quiet.
- Results: Current vs Proposed percent match as the headline numbers; kappa beside them with a
  plain-language tooltip ("agreement after removing what would match by chance; 0 = chance,
  1 = perfect; above 0.6 is usually good").
- "Newly wrong (N)" and "Still wrong (N)" lists, each row with the "You said: …" eyebrow above
  the full verdict control, so outliers are rejudged in place.
- Existing branches stay: daily token cap, parts changed since drafting, another Jev job
  running, no disagreement (nothing drafted).

### 5.5 A Tagged code (prototype tab 4)

Header:
- Code name (editable), then a top line with only "86% agreement with Jev", "412 / 4,847
  highlights tagged" (tags over all non-facilitator highlights) and threshold (editable).
- Header items each stay on one line; the row wraps between items, not inside them.
- Buttons: "Check for drift" (quiet) and "Mark complete" (filled).
- Definition in full, editable in place.
- On its own line directly below the definition (and its read-only rules), above the proposal:
  "⚑ 2 corrections ▾" and "version 3". Each opens its panel right below that line; when both
  are open, corrections come first, then versions.
- "⚑ N corrections ▾" opens the corrections in place: a line saying looking or dismissing never
  forces a rerun; each corrected highlight with a "You said: Yes · Jev 0.41, not tagged"
  eyebrow and the full verdict control; a quiet "Dismiss flag" (verdicts stay).
- "Check for drift" opens the same proposal panel as 5.4, drafted from the corrections, with
  the warning line above its buttons: "Accepting a new definition marks this code Out of date:
  you'll bulk tag it again. A threshold-only change does not." Results include Newly wrong and
  Still wrong.

Checklist (stacked, one line per item, nudges but never gates):
- ☐ Judge at least 1 highlight in each score band
- ☐ Judge at least 1 highlight below the threshold
- ☐ Mark complete

Score bands: 0.95, 0.85, 0.75, 0.65, 0.55, then "Below threshold · anything that should be
tagged?". Each band lists 5 unjudged highlights at once (not a deck), each row with Jev's score,
the text clamped to two lines (click the text or "more" to expand), and the full verdict
control. Once a band has at least one verdict, a plain caret (▾ / ▸, no outline, no hover text,
vertically centred on the band label) collapses or expands it. Collapsing is manual only. The
full above-threshold list stays one click away. "Mark complete" makes the code Finished; it
folds into the Finished group and the progress bar moves. Reopen undoes it.

### 5.6 Bulk tagging (between Reviewing and Tagged)

Unchanged in behaviour: "Tag all highlights" when Ready; progress bar with Cancel; Resume after
an interruption or gaps; Out of date after a name, definition or rules change (threshold
changes don't count). Its placement follows the hierarchy: in the Ready state it is the filled
button where "Check for drift" sits in Reviewing. (Not drawn in the prototype; builder's call
within these rules.)

## 6. Shared components

- Verdict control, used everywhere a verdict is given (cards, disagreements, Newly wrong /
  Still wrong, corrections, band rows): ☆ · Yes · Edge case · No · F, in that order. Same
  behaviour everywhere; smaller outside cards.
- "You said: …" eyebrow, directly above the verdict control, wherever a past verdict matters.
- Other-code chips (`components/OtherCodes.tsx`) on every row with the verdict control (deck
  cards, the deck's Below threshold list, band rows and the tagged list, corrections,
  disagreements, Newly wrong / Still wrong): a chip per other code whose final is yes, × on a
  chip records a No for that code, and "+ add code" is a dropdown of the codebook's other
  active codes (choosing one records a Yes). A chip is a verdict on another code, so it never
  counts in this code's session. On a card the chips sit above the verdict row; on small rows
  they sit under the text (band and Below threshold rows) or beside the verdict control where
  it comes before the text (corrections, disagreements, outliers), so long highlights stay
  readable.
- Clamped text: two lines, "more" / "less", and clicking the text toggles too (not while
  selecting text). The toggle appears only when the text is actually cut off.
- Hover explanations replace lines of explanatory text (unlock ring, status dots, pills).

## 7. Decisions to carry into the build

- Edge case counts as Yes everywhere a verdict is counted (final tag, agreement, unlock,
  corrections, drift disagreements). It is stored as a Yes with an edge-case flag. The export
  marks it, so provenance keeps the distinction. Edge cases go to Jev as boundary examples,
  separate from starred best examples.
- Agreement in the header and code list is agreement on the current version; the rule is in
  8a ("Agreement everywhere means the current version").
- "Done reviewing" is renamed "Check for drift".
- Needs review threshold is 5 corrections (today `bulk.correction_warn_at` is 3).
- A name or definition edit re-embeds that code's query automatically, so Find more never
  blocks and no embeddings prompt is shown. (Small paid OpenAI call; see `backend-impact.md`.)
- Unlock stays at 5 (either path). The researcher remembered 15 in practice; the likely cause
  is the streak restarting, which the unlock hover must now explain.

## 8. Approaches considered

- **A. Reshape the current app in phases (chosen, after C).** Keep the sidebar-and-page layout;
  rebuild the code page by stage. Keeps backend rules intact and limits regressions (there are
  no frontend tests).
- **B. Rebuild the frontend from scratch.** Ruled out: nothing usable until the end, one large
  review, regressions hard to see without frontend tests.
- **C. Clickable mockups first, then A (chosen).** Done: `prototype.html`.

Suggested phases for A (each one shippable): 1) code list; 2) Reviewing page (header, deck,
session count, Run sample swap); 3) proposal panel and code history; 4) Tagged page (bands,
checklist, corrections, drift on a tagged code); 5) edge-case verdict end to end (after the
migration question is answered); 6) removals and copy (batch bar, versions panel, child codes,
embeddings prompt, "Check for drift" rename).

## 8a. Calls made after the builder check (Claude's; the researcher can overturn them)

- **Agreement everywhere means the current version** (revised 2026-12-06; this first read
  "verdicts since the last change", which showed Family life as 0% from 1 verdict). The
  Reviewing header, the Tagged header and the code list show agreement on the current version
  (`judgments.agreement_current_many`, the overview's `agreement_current`): every
  non-facilitator highlight with a verdict for the code, at the researcher's latest verdict
  whenever it was given, paired with Jev's call under the current version. That call is the
  newest AI row written at or after the code's last change (any AI row with no change since
  import), which includes an exactly accepted proposal's test answers, sample reruns, Find more
  and bulk calls made since; else, when the newest accepted proposal's Jev test finished and
  asked, as its proposed question, the question the code now reads (each of name, definition,
  include and exclude equals the proposed value, else the proposal's base; the threshold is not
  compared, because it is not part of the question) and the accept wrote no test calls (a
  partial or threshold-edited accept), that test's answer to the proposed question. A verdict with neither is left out and counted as
  `skipped`. Jev yes is at or above the current threshold; an edge case is a yes. The hover
  reads "N verdicts compared with Jev's calls on the current version", plus "M older calls
  left out" when any were skipped; with no pairs the header says "No verdicts to compare with
  Jev yet" and the list "—". `unlock_status`'s own agreement (verdicts since the last
  refinement or change) still drives the agreement warning under "Tag all highlights".
- **Setup tools are hidden, not deleted.** This build is still single-user. Codebook import,
  the first highlight embedding and the old setup panel move behind a quiet "Researcher setup"
  link (for preparing the preloaded codebook). The versions panel, batch bar and child / move
  code controls are removed from the UI; their backend routes stay.
- **When Getting started shows.** When the current codebook has no sample run and no human
  verdicts. It can be reopened from the "Researcher setup" link. It never shows over existing
  work.
- **An Out of date code opens the Reviewing page.** After an accepted name, definition or rules
  change, unlock restarts and a sample rerun starts, so the code is back in the Reviewing stage:
  the deck, the unlock ring, and a quiet line "Bulk tags are out of date (298 tagged before the
  change)". When it unlocks again, "Tag all highlights" replaces "Check for drift" as the
  filled button. Its list row keeps the yellow dot until it is re-tagged.
- **Rules are visible, not hand-editable.** The code's current include and exclude rules show
  under the definition, read-only. They change only through an accepted proposal (as today), so
  no new rules write path is needed.

## 8b. The researcher's answers to the builder check and backend questions (2026-12-06)

1. **Deck contents.** The deck holds the sample and Find more's results that Jev scored at or
   above the threshold. The rest of both, below the threshold or unanswered, go to a collapsed
   "Below threshold" list under the deck (verdict control on each row, clamped text). (Changed
   by the researcher on 2026-12-07: the deck first held the whole sample.)
2. **Other-code chips on a card.** Codes the researcher applied, plus any code Jev scored at or
   above that code's threshold in a sample, find-more or bulk run. Chips look the same
   whoever applied them (no "Jev" mark, decided: it adds clutter). Removing a chip records a
   No for that code. Only the current code's score is hidden until a verdict.
3. **Check for drift on a Tagged code.** Drafts from every current disagreement, with the
   corrections listed first in the prompt so the model weighs them most.
4. **Edge-case flag.** Stored in `highlight_mark` with `kind="edge_case"`, per code; no
   migration. `judge()` clears it on a No, as it unstars today.
5. **Auto re-embed.** Approved: a name or definition edit (and an accepted proposal, and a new
   code) re-embeds that code's query without asking. Update the embeddings rule in `CLAUDE.md`
   §4 in the same commit.
6. **"Run sample" on one code.** Approved: build a single-code sample run (a fresh random draw
   asking only that code), so it never replaces other codes' samples. This is new backend work;
   today's per-code button only reruns an existing sample.
7. **Edge cases and drift.** An edge case feeds drift only when it disagrees with Jev's call
   (it is then an ordinary disagreement, sent to the model flagged as an edge case so the
   proposal can draft an include rule). Edge cases Jev agrees with trigger nothing, so no extra
   paid drafts.
8. **Dismissed corrections.** They keep their place at the front of drift drafts. Dismissing
   only clears the flag; someone may dismiss just to quiet it, and as more disagreements accrue
   the corrections should still count most.
9. **Config.** Approved: `bulk.correction_warn_at` 3 → 5; band spot-check settings
   (`spot_check_bands: [0.95, 0.85, 0.75, 0.65, 0.55]`, `spot_check_per_band: 5`, a band
   half-width, `spot_check_below_threshold: 5`) replacing `spot_check_above/below/band`; a new
   `jev.max_edge_examples` cap.
10. **Session count.** Approved: localStorage per code for now; a server record waits for the
    hosted test.

## 9. Left to the builder

- Component structure, state management and styling, within the hierarchy above.
- Exact copy for hover explanations, as long as it says what the prototype says.
- How the Ready state's "Tag all highlights" and the bulk progress bar sit in the header.
- How the "corrections waiting" tray opens (popover or panel), as long as it lists only the
  finished codes with corrections and their counts.

## 10. Open items (the researcher answers these before the affected phase)

None. All were answered (section 8b).

Builder note: hiding Jev's score also means not exposing the found / below-threshold split or
the AI-fallback `final` on a card before a verdict (`backend-impact.md` item 6).
