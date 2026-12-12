// Mirrors the dicts the backend routers serialize, not backend/app/schemas.py.

export type CodeStatus = "ACTIVE" | "RETIRED";

/** GET /codebooks/current `codes[]` and PATCH /codes/{id}. Children have `children: []`. */
export interface CodeOut {
  id: number;
  name: string;
  definition: string;
  parent_code_id: number | null;
  status: CodeStatus;
  threshold: number;
  display_order: number;
  exemplar_count: number;
  /** True for a top-level code whose current family note is not empty; always false for children. */
  has_note: boolean;
  children: CodeOut[];
}

/** GET and PUT /codes/{id}/note. Only top-level codes have notes. */
export interface FamilyNote {
  code_id: number;
  text: string;
  /** When the current note was saved; null when the family has no note yet. */
  updated_at: string | null;
}

export interface Codebook {
  id: number;
  name: string;
  codes: CodeOut[];
  /** Human (non-AI) coding rows on this codebook's codes; a re-import leaves them behind. */
  human_judgments: number;
}

/** PATCH /codes/{id}. Omitted fields are unchanged; `parent_code_id: null` moves to the top level. */
export interface CodeEdit {
  name?: string;
  definition?: string;
  threshold?: number;
  parent_code_id?: number | null;
  status?: CodeStatus;
}

export interface ImportResult {
  codebook_id: number;
  parents: number;
  children: number;
  exemplars: number;
  warnings: string[];
}

export interface EmbeddingStatus {
  highlights_total: number;
  highlights_embedded: number;
  stale_codes: number;
  est_tokens: number;
  est_usd: number;
}

export interface EmbedResult {
  tokens_used: number;
}

/** "cancelled" is set only on a bulk run, after POST /runs/{id}/cancel stops it between batches. */
export type RunState = "running" | "done" | "failed" | "cancelled";

/** "sample": random highlights judged against every active code. "find_more": one code's
 * similarity search. "bulk": one code asked about every highlight with no verdict. Runs from
 * before the sample run existed have no kind. */
export type RunKind = "sample" | "find_more" | "bulk";

/** A sample run sets `few`; a find-more run sets `hard_to_find`. Both mean positives below
 * `hard_to_find_below`. A sample run's `tries` counts highlights Jev answered for the code. */
export interface RunCodeProgress {
  positives: number;
  tries: number;
  hard_to_find?: boolean;
  few?: boolean;
}

/** A failed run may carry only `kind` and `error`; a run that has not reported yet may be null. */
export interface RunSummary {
  kind?: RunKind;
  /** Set on a sample rerun and a bulk run: the one code it judged. */
  code_id?: number;
  /** Set on a sample rerun: the sample run whose highlights it reused. */
  rescore_of?: number;
  /** Set on a bulk run: highlights answered plus those left (recomputed on resume), those
   * answered, and those at or above the threshold. */
  total?: number;
  answered?: number;
  positives?: number;
  codes?: Record<string, RunCodeProgress>;
  missing_answers?: number;
  /** Requests that still failed after the client's retries; the run skipped those highlights. */
  failed_requests?: number;
  error?: string;
}

export interface RunStatus {
  id: number;
  scope_code_id: number | null;
  status: RunState;
  started_at: string | null;
  finished_at: string | null;
  requests: number;
  tokens_used: number;
  summary: RunSummary | null;
}

/** One code's result in its current sample: the newest sample run that is not running and
 * answered for the code at least once. */
export interface SampleProgress extends RunCodeProgress {
  run_id: number;
}

/** GET /runs/overview. Both maps are keyed by code id. */
export interface RunOverview {
  sample_size: number;
  samples: Record<string, SampleProgress>;
  find_more: Record<string, RunStatus>;
}

export interface RunStarted {
  run_id: number;
}

export interface Agreement {
  n: number;
  both_yes: number;
  both_no: number;
  human_only: number;
  ai_only: number;
  percent_match: number | null;
  kappa: number | null;
}

export type HumanDecision = "applied" | "not_applied";
export type HighlightReviewStatus = "not_started" | "in_progress" | "completed";

export interface OtherCodeFinal {
  code_id: number;
  name: string;
  final: boolean | null;
}

/** One highlight row of GET /codes/{id}/review. */
export interface Row {
  highlight_id: number;
  conversation_id: number | null;
  project_id: number | null;
  conversation_title: string | null;
  /** Who speaks most in the highlight; hosted only, once the speakers are loaded. */
  speaker: string | null;
  text: string;
  ai_probability: number | null;
  human: HumanDecision | null;
  final: boolean | null;
  status: HighlightReviewStatus;
  /** Where the row came from: the sample run, a find-more similarity pick, or a find-more
   * random pick (sample wins). Null for a final yes from none of these. */
  source: RowSource | null;
  /** What wrote Jev's newest call shown in `ai_probability`: the sample (or a rerun of it), a
   * Find more run, the bulk run, or an accepted proposal's test. Null without a call. */
  call_source: CallSource | null;
  /** Starred as a good example of this code; Jev always sees it as one that fits. */
  starred: boolean;
  /** Marked as a facilitator turn, for every code. */
  facilitator: boolean;
  /** The verdict is a Yes marked as an edge case: weak but in. Never true with `starred`. */
  edge_case: boolean;
  other_codes: OtherCodeFinal[];
}

export type RowSource = "sample" | "search" | "random" | "bulk";

export type CallSource = "sample" | "find_more" | "bulk" | "proposal";

export interface ReviewData {
  code: { id: number; name: string; definition: string; threshold: number; status: CodeStatus };
  /** The code's current sample run (newest not running, with an answer for the code), or null. */
  sample_run_id: number | null;
  /** Runs with search picks for this code, newest first. */
  find_more_run_ids: number[];
  agreement: Agreement;
  /** Highlights from the latest sample or any find-more run at or above the threshold or with
   * a final yes, then other final yeses. Each highlight is in one section only. */
  found: Row[];
  /** Find-more similarity picks not found, including unscored ones. */
  below_threshold: Row[];
  /** The current sample's highlights scored for this code and find-more random picks, not found. */
  random: Row[];
  /** Every facilitator turn (all codes), newest mark first; left out of the sections above. */
  facilitator: Row[];
  /** The review deck: the current sample plus find-more highlights Jev scored at or above the
   * threshold, unjudged first, in an order seeded by the sample run. */
  deck: Row[];
  /** Find-more highlights Jev scored below the threshold or not at all, whatever their verdict;
   * highest score first. */
  deck_below: Row[];
}

/** One of the researcher's verdicts on a highlight for a code, from GET .../history. */
export interface HistoryVerdict {
  applied: boolean;
  edge_case: boolean;
  at: string;
  /** The code's version when the verdict was given. */
  version: number;
}

export interface HighlightHistory {
  verdicts: HistoryVerdict[];
}

export interface JudgmentRequest {
  code_id: number;
  highlight_ids: number[];
  applied: boolean;
  /** Only with `applied: true`: marks the Yes as an edge case (clears a star); a plain Yes clears the mark. */
  edge_case?: boolean;
}

/** A code's editable values as a drift proposal sees them. */
export interface CodeValues {
  name: string;
  definition: string;
  threshold: number;
  include: string[];
  exclude: string[];
}

export type ProposalStatus = "suggested" | "accepted" | "dismissed" | "rolled_back" | "no_change" | "failed";
export type ScoreStatus = "none" | "running" | "done" | "failed";
/** The one kind of boundary move a drafted proposal makes. */
export type ChangeType = "narrow" | "widen" | "reframe" | "threshold_only" | "no_change" | "rewrite";
/** `rules` covers both the include and the exclude list. */
export type ProposalPart = "name" | "definition" | "threshold" | "rules";

/** "Test with Jev": agreement under the current question (`before`) and the proposed one
 * (`after`). A failed score may carry only `error`. */
export interface ProposalScoreSummary {
  before?: Agreement;
  after?: Agreement;
  missing_answers?: number;
  failed_requests?: number;
  error?: string;
}

/** The values an accept wrote, plus its code_revision ids; a rollback adds its own ids. */
export interface ProposalApplied extends Partial<CodeValues> {
  edited?: boolean;
  revision_ids?: number[];
  rollback_revision_ids?: number[];
  /** AI calls written from the Jev test on accept (0 when the accept differs from what was tested). */
  test_calls_written?: number;
  /** The test's current-question answers written back on rollback. */
  rollback_calls_written?: number;
}

export interface ProposalAIMetadata {
  model: string;
  reasoning_effort: string;
  prompt: string;
  input_tokens: number;
  output_tokens: number;
  /** Set on a drafted proposal (missing on ones drafted before change types). */
  change_type?: ChangeType;
  /** Judged highlights for the code when drafted; a no-change answer waits for more. */
  judged_count?: number;
  /** "rewrite" for a proposal from "Rewrite from examples". */
  mode?: "rewrite";
  /** A rewrite's judged highlights sent to the model. */
  example_count?: number;
  /** Set on a failed draft. */
  error?: string;
}

/** POST /codes/{id}/drift, GET /codes/{id}/proposals (newest first), GET /proposals/{id}, and
 * the accept, dismiss and rollback routes. */
/** Set only on POST /proposals/{id}/accept: the sample rerun started for a name, definition
 * or rules change (null for other parts). */
export type Resample =
  | { started: true; run_id: number; highlights: number }
  | { started: false; reason: string };

export interface Proposal {
  resample?: Resample | null;
  id: number;
  code_id: number;
  status: ProposalStatus;
  /** The code's values when the proposal was drafted. */
  base: CodeValues;
  /** Only the fields that change. */
  proposed: Partial<CodeValues>;
  applied: ProposalApplied | null;
  /** A no-change answer's one-sentence reason; empty for a suggested change. Older proposals
   * may carry a longer rationale. */
  rationale: string;
  /** Null for proposals drafted before change types. */
  change_type: ChangeType | null;
  /** Highlight ids whose latest human and AI calls differed when drafted. */
  disagreements: number[];
  session_judgments: number;
  ai_metadata: ProposalAIMetadata | null;
  tokens: number;
  score_status: ScoreStatus;
  score_summary: ProposalScoreSummary | null;
  created_at: string;
  decided_at: string | null;
  /** For a suggested proposal, the parts whose live value no longer matches `base`; accepting
   * them is refused. Empty for any other status. */
  stale_parts: ProposalPart[];
}

/** POST /codes/{id}/drift: the drafted (or already open) proposal, or no disagreement. */
export type DriftResult = Proposal | { status: "no_disagreement" };

/** GET /drift/spend: tokens of today's (local day) proposals and the daily cap. */
export interface DriftSpend {
  today_tokens: number;
  cap_tokens: number;
}

/** One judged highlight that still disagrees with the researcher under a proposal. */
export interface ProposalOutlier {
  highlight_id: number;
  text: string;
  human: "applied" | "not_applied";
  current_p: number;
  proposed_p: number;
  /** As a review row's `other_codes`. */
  other_codes: OtherCodeFinal[];
}

/** GET /proposals/{id}/outliers: the last Jev test, sorted into groups. */
export interface ProposalOutliers {
  /** Disagreed before and still disagrees. */
  still_wrong: ProposalOutlier[];
  /** Agreed before, disagrees under the proposal. */
  newly_wrong: ProposalOutlier[];
  fixed: number;
  agreeing: number;
  /** Highlights missing an answer in the test. */
  unscored: number;
}

/** POST /proposals/{id}/score (202). */
export interface ScoreStarted {
  proposal_id: number;
  score_status: "running";
}

/** POST /proposals/{id}/accept. `values` may name only fields of the chosen parts. */
export interface AcceptProposalRequest {
  parts: ProposalPart[];
  values?: Partial<CodeValues>;
}

export interface NewCode {
  name: string;
  definition: string;
  parent_code_id: number | null;
}

/** GET /codes/{id}/bulk `unlock`: either path unlocks. `refined_at` is the latest refinement,
 * null when the code has had none (then `judged_since_refinement` is 0). Agreement is over the post-refinement judgments (the streak window
 * with no refinement); `agreement_warning` only warns. */
export interface BulkUnlock {
  unlocked: boolean;
  path: "refinement" | "clean_streak" | null;
  judged_since_refinement: number;
  needed: number;
  streak: number;
  streak_needed: number;
  refined_at: string | null;
  agreement: Agreement;
  agreement_warning: boolean;
  /** The verdict that last restarted the in-a-row count: the researcher's Yes / No and Jev's
   * probability for it; null when nothing restarted it. */
  streak_breaker: { highlight_id: number; human: boolean; ai_probability: number } | null;
  /** The code's last name, definition or rules change; null when it has had none. */
  changed_at: string | null;
  change_kind: "revision" | "rules" | null;
}

/** One change in a code version: rules are `include` / `exclude`, newline-joined. `before` is
 * null for a field set for the first time. */
export interface CodeVersionChange {
  field: string;
  before: string | null;
  after: string | null;
}

/** GET /codes/{id}/versions, oldest first. Version 1 is the import or creation. */
export interface CodeVersion {
  version: number;
  at: string;
  summary: string;
  changes: CodeVersionChange[];
}

/** "running": the newest bulk run is running, even if it went stale. "done": the current bulk run
 * finished, with or without unanswered highlights. "interrupted": it was cancelled or failed.
 * "stale": the newest bulk run started before the code's last name, definition or rules change. */
export type BulkStateName = "locked" | "ready" | "running" | "done" | "interrupted" | "stale";

/** Jev's answers in the run at the code's current threshold, leaving out facilitator turns. */
export interface BulkTotals {
  above: number;
  below: number;
  unanswered: number;
}

/** Each non-facilitator highlight in one bucket: a verdict, else Jev's newest call, else unanswered. */
export interface ReviewCounts {
  human_applied: number;
  human_not_applied: number;
  ai_applied: number;
  ai_not_applied: number;
  unanswered: number;
  corrections_since_bulk: number;
}

/** Verdicts that overturned Jev's call since the bulk run finished, the code was marked
 * complete, or the flag was dismissed; empty without a done current run. */
export interface BulkCorrections {
  count: number;
  highlight_ids: number[];
  warn: boolean;
}

/** GET /codes/{id}/bulk. `run` and `totals` are the current run's, or while stale the newest
 * run's (so the old totals can show as out of date); null with no bulk run. */
export interface BulkState {
  state: BulkStateName;
  unlock: BulkUnlock;
  run: RunStatus | null;
  totals: BulkTotals | null;
  review_counts: ReviewCounts;
  corrections: BulkCorrections;
  complete: boolean;
}

export interface AgreementCurrent {
  n: number;
  percent_match: number | null;
  kappa: number | null;
  skipped: number;
}

export interface BulkOverviewEntry {
  state: BulkStateName;
  /** Computed only while locked, ready or stale; false otherwise. */
  unlocked: boolean;
  corrections: number;
  warn: boolean;
  complete: boolean;
  /** The current bulk run's totals at the code's threshold; null without a current run. */
  totals: BulkTotals | null;
  /** Counts toward unlock, from `unlock_status`: either path unlocks. */
  unlock: { judged_since_refinement: number; needed: number; streak: number; streak_needed: number };
  /** Agreement over verdicts since the last change to the code (drives the agreement warning);
   * null percent when `n` is 0. */
  agreement: { n: number; percent_match: number | null };
  /** Agreement on the current version, shown in the header and the code list: each
   * non-facilitator highlight's latest verdict against Jev's call under the current version;
   * `skipped` counts verdicts whose only Jev call predates it. Null percent and kappa when `n` is 0. */
  agreement_current: AgreementCurrent;
  /** Non-facilitator highlights whose final is yes. */
  tags: number;
  /** The non-facilitator corpus. */
  corpus_total: number;
  /** The code has a current sample. */
  has_sample: boolean;
}

/** GET /bulk/corrections: every complete code of the current codebook with corrections, by name,
 * each with its corrections as review rows, newest verdict first. */
export interface AllCorrections {
  codes: { code_id: number; name: string; rows: Row[] }[];
}

/** GET /bulk/overview: every active code of the current codebook, keyed by code id. */
export type BulkOverview = Record<string, BulkOverviewEntry>;

/** GET /codes/{id}/bulk/highlights?page=: the current bulk run's above-threshold highlights
 * with no verdict, by descending probability. Rows carry `source: "bulk"`. */
export interface BulkHighlightsPage {
  total: number;
  page: number;
  page_size: number;
  rows: Row[];
}

/** One Jev-score band of a spot-check: highlights the bulk run called within the band around
 * `center`, at or above the threshold. `rows` is empty when the band has no candidates. */
export interface SpotCheckBand {
  center: number;
  rows: Row[];
}

/** GET /codes/{id}/bulk/spot_check: random unjudged highlights from the current bulk run, per
 * score band (high to low; bands wholly below the threshold are left out) and below the
 * threshold. The draw is seeded by the bulk run, so a refetch returns the same rows. Rows carry
 * `source: "bulk"`. */
export interface SpotCheck {
  bands: SpotCheckBand[];
  below_threshold: Row[];
}

/** Recorded on completion: `unanswered` is the bulk run's gaps; the other fields are there only
 * when a spot-check was done, where `agreed` compares each verdict with the bulk run's own call at
 * the current threshold. */
export interface SpotCheckResult {
  shown?: number;
  judged?: number;
  agreed?: number;
  unanswered: number;
}

export type CompletionAction = "completed" | "reopened" | "flag_dismissed";

/** POST /codes/{id}/complete, /reopen and /flag/dismiss: the row written. */
export interface CodeCompletion {
  id: number;
  code_id: number;
  action: CompletionAction;
  note: string | null;
  spot_check: SpotCheckResult | null;
  bulk_run_id: number | null;
  created_at: string | null;
}
