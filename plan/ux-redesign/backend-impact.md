# Backend impact of the UX redesign

What the backend already supports for each decision in `design.md`, the smallest change
needed, and what needs the researcher's answer first. Checked against the code on 2026-12-06
(read-only). Paths are under `backend/app/` unless noted; line numbers will drift.

## The researcher's answers (2026-12-06)

| Item | Answer |
|---|---|
| Edge-case storage (1) | `highlight_mark` with `kind="edge_case"`. No migration. |
| Auto re-embed (15, 18) | Approved. Change the embeddings rule in `CLAUDE.md` §4 in the same commit. The one-time highlight embed stays researcher preparation. |
| Per-code "Run sample" (16) | Build a single-code sample run. |
| Edge cases and drift (3) | Only edge cases that disagree with Jev feed drift (as flagged disagreements). No new trigger. |
| Drift on a tagged code (19) | Every current disagreement, corrections listed first in the prompt. |
| Config changes (2, 10, 12) | Approved: `correction_warn_at` 5, band settings, `jev.max_edge_examples`. |
| Session count storage (5) | localStorage now. |
| Other-code chips (row_builder) | Codes the researcher applied plus codes Jev scored at or above threshold in sample, find-more or bulk runs; chips look the same whoever applied them. |
| Deck contents (review) | Sample plus Find more's at-or-above-threshold results; Find more's below-threshold results in a collapsed list. |
| Dismissed corrections (19) | Keep "corrections first" emphasis in drift prompts. Dismiss only clears the flag. So "corrections" for drift means every verdict that overturned the bulk run's call since its first finish, ignoring `flag_dismissed` rows (unlike the flag count, which resets on dismiss). |

## Item by item

1. **Three-way verdict.** A verdict is a `coding` row with `is_ai_generated=False`, `status`
   "applied" / "not_applied" (`models.py:70-84`), written by `judgments.judge` / `_add_human`
   (`services/judgments.py:76-101`) via `POST /judgments`. Every reader compares
   `status == "applied"` (final, agreement, unlock, corrections, drift, export), so an edge
   case stored as applied already counts as yes everywhere. Change: `edge_case: bool = False`
   on `JudgmentRequest` (`schemas.py:46`), write the flag in `_add_human`, expose it in
   `row_builder` (`judgments.py:300-320`), and in the export. If stored in `highlight_mark`,
   `judge()` must clear it on a No, as it unstars today (`judgments.py:84-86`).
2. **Edge cases as Jev boundary examples.** Not supported. Add a boundary section to
   `build_instructions` (`services/jev.py:40-78`), fed from `search_run.code_instructions`
   (`services/search_run.py:90-125`), excluding them from the accepted examples. Cap from
   config. The instruction hash changes automatically; proposal tests share the same path.
3. **Include rule drafted from edge cases.** Not supported. `drift.draft` returns None without
   disagreements (`drift.py:371-373`). Add an "edge cases since the last change" prompt section
   (window from `bulk_unlock.last_change_at`, `bulk_unlock.py:31-49`). `CHANGE_FIELDS` already
   allows `include` for narrow, widen and reframe (cap `PROPOSAL_MAX_RULES = 2`).
4. **Drift only on "Check for drift".** Frontend only: remove the unmount draft in
   `frontend/src/components/ReviewPane.tsx:148-160`, rename `endSession`, add the every-10
   prompt. Update the "Drift check" pointer in `CLAUDE.md`.
5. **Session count survives navigation.** Today React state (`ReviewPane.tsx:109`). A per-code
   localStorage set of highlight ids is frontend-only (`CodeList` and `FamilyNote` already use
   localStorage). A server version needs a new table, because a check with no disagreement
   writes nothing today.
6. **Hide Jev's score until a verdict.** Display only (`ai_probability`, `judgments.py:305`).
   Three other leaks must be hidden too: `final` falls back to Jev's call with no human verdict
   (`:307`, `:51-56`); each row's `other_codes[].final` does the same; and the review's
   `found` / `below_threshold` split is Jev's call (`:357-366`). The deck should draw from the
   merged list without exposing that split before a verdict.
7. **Unlock explanation.** `unlock_status` (`services/bulk_unlock.py:72-126`) returns counts,
   `path` (only once unlocked) and `refined_at`. Add `streak_breaker` (`highlight_id`, `human`,
   `ai_probability`, `at`; the loop at `:97-104` breaks without recording it), `changed_at`
   and `window_reason` (definition edit, accepted / dismissed / rolled-back proposal, rules,
   restore).
8. **Per-highlight verdict history.** Human rows are never deleted, but there is no endpoint.
   Add `GET /codes/{id}/highlights/{hid}/history`. "Code version" is not stored: derive it as
   1 + the number of change events (name / definition `code_revision` rows and `code_rules`
   rows) before each verdict, grouping rows written by one accept.
9. **Code list in one call.** `GET /bulk/overview` (`routers/bulk.py:58`,
   `bulk_state.overview` `:241-268`) gives state, unlocked, corrections, warn, complete,
   totals. Status mapping: Reviewing = locked, Ready = ready, Tagged = done and not complete,
   Finished = complete, Out of date = stale (running and interrupted also exist). Add the
   unlock counts, `percent_match` and a tag count (final yes) to the overview.
10. **Needs review at 5.** `bulk.correction_warn_at: 3` (`backend/config.yaml:62`, used at
    `bulk_state.py:142`). `warn` is computed for any done code, so the frontend gates on
    `complete`. Config change to 5.
11. **Cross-code corrections tray.** Per code only (`GET /codes/{id}/bulk/corrections`). Either
    fan out from the frontend for complete codes with `corrections > 0`, or add
    `GET /bulk/corrections`.
12. **Spot-check by score band.** Today `spot_check` (`bulk_state.py:301-331`) draws 10 above
    and 10 within 0.15 below. Replace with config `bulk.spot_check_bands: [0.95, 0.85, 0.75,
    0.65, 0.55]`, `spot_check_per_band: 5`, a band half-width (for example 0.05) and
    `spot_check_below_threshold: 5`; return `{bands: [{center, rows}], below_threshold: rows}`.
    Decide how bands under a high threshold (0.55 when the threshold is 0.7) are handled. The
    draw uses a fresh `random.Random()` (`routers/bulk.py:70`), so seed it with the run id to
    keep bands stable across navigation. `POST /codes/{id}/complete` still fits (it doesn't
    gate on judging); a per-band breakdown fits in the existing `spot_check` JSON. A spot-check
    No after the run finished counts as a correction.
13. **"412 / 4,847 highlights tagged".** Derivable from `review_counts` in
    `GET /codes/{id}/bulk` (`bulk_state.py:168-182`): tagged = human_applied + ai_applied,
    total = all five buckets. Optionally add `corpus_total`.
14. **Revision list and word diff.** `GET /codes/{id}/revisions` (`routers/codebook.py:133-147`)
    returns `{field, before, after, created_at}` from `code_revision` only; rules live in
    `code_rules`, and there is no version number or summary. Add a per-code versions endpoint
    that merges both, numbers versions (same rule as item 8) and adds a one-line summary from
    the source (proposal `change_type`, user edit, restore). The word diff can be done in the
    frontend.
15. **Inline edit and auto re-embed.** `PATCH /codes/{id}` exists (`codebook_edit.edit_code`,
    `:43-81`) and sets `query_stale` on a name or definition edit. Add
    `embeddings.embed_codes(db, client, [code_id])` reusing `_code_texts` and `_merge`
    (`services/embeddings.py:100-177`), called after a PATCH, an accept (`drift._apply`) and
    `add_code`. Paid (tiny); needs the researcher's agreement and a `CLAUDE.md` change.
16. **Per-code "Run sample".** No per-code fresh sample exists; `rescore_sample` needs an
    existing sample. A single-code sample run would mirror `_rescore_sample`
    (`search_run.py:433`) with a fresh draw (`_sample`, `:385`). Paid Jev run.
17. **Getting started.** Supported: add `POST /codes`; retire `PATCH /codes/{id}`
    `{status: "RETIRED"}`; sample `POST /runs` (needs no embeddings; paid).
18. **Removed UI pieces.** Batch bar, versions panel, child / move codes: nothing in the
    backend depends on them. The embeddings prompt is the one real coupling: Find more returns
    409 unless every highlight is embedded and the code's query is fresh
    (`search_run.py:681-689`), so item 15 plus a one-time highlight embed must replace it.
19. **Dismiss flag and drift on a tagged code.** `POST /codes/{id}/flag/dismiss` appends
    `flag_dismissed`, which moves the corrections baseline only. Drift uses current
    disagreements, so corrections feed it (dismissed or not). Accepting a name, definition or
    rules part reopens a complete code, marks the bulk run stale, and starts a paid sample
    rerun automatically (`routers/drift.py:91-93`); a threshold-only accept does none of that.
    The design's warning line matches this.
20. **Proposal panel data.** `GET /proposals/{id}` returns `disagreements` as highlight ids
    only. Add disagreement rows (text, current verdict and edge flag, Jev score) via
    `row_builder`; decide whether the eyebrow shows the verdict now or at draft time.
    `GET /proposals/{id}/outliers` already returns `newly_wrong` / `still_wrong` with text,
    `human` (verdict at test time), `current_p`, `proposed_p`.

## `CLAUDE.md` updates that ride with the change

- The "Drift check" pointer (item 4): drafting only on "Check for drift".
- The embeddings rule in §4 (item 15), if auto re-embed is approved.
- The spot-check description in §4 (item 12).
- The test count in §2 when tests are added.
