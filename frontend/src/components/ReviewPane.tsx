import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorDetail } from "../lib/api";
import { mapSpotRows, replaceRow } from "../lib/rows";
import { addToSession, clearSession, sessionIds } from "../lib/session";
import { stageOf } from "../lib/stage";
import { isVerdict, type VerdictAction } from "../lib/verdict";
import type { BulkOverviewEntry, BulkState, Codebook, CodeOut, Proposal, ReviewData, Row, RunStatus, SpotCheck } from "../lib/types";
import CodeHeader from "./CodeHeader";
import FamilyNote from "./FamilyNote";
import ProposalPanel, { type DriftState } from "./ProposalPanel";
import ReviewDeck from "./ReviewDeck";
import TaggedView, { TaggedCorrections } from "./TaggedView";

interface Props {
  codeId: number;
  /** The current codebook; a new object (after an edit) triggers a refetch. */
  codebook: Codebook;
  activeCodes: CodeOut[];
  /** Changes when a run finishes, so the review, bulk state and spot-check are refetched. */
  refreshKey: number;
  /** The newest run, polled by App while it runs. */
  run: RunStatus | null;
  /** Find more, a sample rerun (`rescoreSample`) or a fresh one-code sample (`sample`); throws the api error. */
  onStartRun: (codeId: number, rescoreSample?: boolean, sample?: boolean) => Promise<void>;
  /** Starts a bulk run for the code; throws the api error (e.g. a 409 while locked). */
  onStartBulk: (codeId: number) => Promise<void>;
  /** Resumes an interrupted bulk run; throws the api error. */
  onResumeBulk: (runId: number) => Promise<void>;
  /** This code's entry in GET /bulk/overview; undefined until it loads (and for a retired code). */
  overview: BulkOverviewEntry | undefined;
  /** After the header saves a name, definition or threshold edit: reloads the codebook. */
  onEdited: () => Promise<void>;
  /** Called after any judgment or status change, so the code list can refresh agreement. */
  onChanged: () => void;
  /** "Check for drift" (the header, the deck's pause and end cards): drafts a proposal from the session's verdicts. */
  onSessionEnd: (codeId: number, judgments: number, rewrite?: boolean) => void;
  /** This code's proposals, newest first; undefined until loaded. */
  proposals: Proposal[] | undefined;
  /** The drift check from this code's latest session end, if any. */
  drift: DriftState | undefined;
  onProposalUpdated: (proposal: Proposal) => void;
  onProposalsRefresh: (codeId: number) => Promise<void>;
  /** After accept or rollback, which may change the code's name, definition and threshold. */
  onProposalDecided: (codeId: number) => Promise<void>;
  /** After a bulk run starts or resumes, and after Mark complete, Reopen or Dismiss, so the code list's bulk overview is reloaded. */
  onBulkChanged: () => void;
  /** Bumped when the code list's corrections flag or tray line is clicked for this code; above 0
   * opens the list and scrolls it into view once it renders. */
  correctionsSeq: number;
}

export default function ReviewPane({
  codeId,
  codebook,
  activeCodes,
  refreshKey,
  run,
  onStartRun,
  onStartBulk,
  onResumeBulk,
  overview,
  onEdited,
  onChanged,
  onSessionEnd,
  proposals,
  drift,
  onProposalUpdated,
  onProposalsRefresh,
  onProposalDecided,
  onBulkChanged,
  correctionsSeq,
}: Props) {
  const [data, setData] = useState<ReviewData | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Distinct highlights judged for this code since its last "Check for drift" (lib/session.ts).
  const [sessionCount, setSessionCount] = useState(() => sessionIds(codeId).size);
  const [noteOpen, setNoteOpen] = useState(false);
  // The note stays mounted once opened, so a save still in flight when collapsed can report.
  const [noteMounted, setNoteMounted] = useState(false);
  const [bulk, setBulk] = useState<BulkState | null>(null);
  const [bulkError, setBulkError] = useState<string | null>(null);
  // The spot-check and the bulk run it was drawn from. The draw is seeded by the run and keeps
  // highlights judged after the run first finished, so a refetch returns the same rows with their
  // current verdicts; rows are also patched locally for instant feedback. It is dropped once that
  // run is no longer current.
  const [spotCheck, setSpotCheck] = useState<SpotCheck | null>(null);
  const [spotCheckRunId, setSpotCheckRunId] = useState<number | null>(null);
  const [spotCheckError, setSpotCheckError] = useState<string | null>(null);
  // Bumped by "Try again" after a failed spot-check fetch.
  const [spotRetry, setSpotRetry] = useState(0);
  if (spotCheck !== null && bulk !== null && (bulk.state === "stale" || bulk.run?.id !== spotCheckRunId)) {
    setSpotCheck(null);
    setSpotCheckRunId(null);
  }
  const [showCorrections, setShowCorrections] = useState(correctionsSeq > 0);
  const [seenCorrectionsSeq, setSeenCorrectionsSeq] = useState(correctionsSeq);
  if (correctionsSeq !== seenCorrectionsSeq) {
    setSeenCorrectionsSeq(correctionsSeq);
    if (correctionsSeq > 0) setShowCorrections(true);
  }
  const correctionsRef = useRef<HTMLDivElement>(null);
  const scrolledCorrectionsSeq = useRef(0);
  // Reviewing, Ready and Out of date judge on the deck; Tagged and Finished on the spot-check.
  const stage = overview
    ? stageOf(overview)
    : bulk?.state === "done" || bulk?.state === "running"
      ? "tagged"
      : "reviewing";
  const deckStage = stage === "reviewing" || stage === "ready" || stage === "out_of_date";
  // A running bulk run shows only the header's progress bar.
  const spotRunId = !deckStage && bulk?.state === "done" ? (bulk.run?.id ?? null) : null;

  // Only the newest review request may set data, so a slow older response can't overwrite it.
  const requestRef = useRef(0);
  // Deck rows patched after a saved change, numbered. A review fetched before a patch's change
  // was saved still holds the older row, so the patch is laid over it until a fetch started
  // after the patch returns.
  const patchSeq = useRef(0);
  const patches = useRef(new Map<number, { row: Row; seq: number }>());
  const fetchReview = useCallback(() => {
    const request = ++requestRef.current;
    const startedAt = patchSeq.current;
    return api.review(codeId).then(
      (d) => {
        if (request !== requestRef.current) return;
        for (const [id, p] of patches.current) if (p.seq <= startedAt) patches.current.delete(id);
        const overlay = (rows: Row[]) => rows.map((r) => patches.current.get(r.highlight_id)?.row ?? r);
        setData({ ...d, deck: overlay(d.deck), deck_below: overlay(d.deck_below) });
        setError(null);
      },
      (err) => {
        if (request === requestRef.current) setError(errorDetail(err));
      }
    );
  }, [codeId]);

  // Judgments move the unlock and edits can make the results stale, so this refetches with the review.
  const bulkRequestRef = useRef(0);
  const fetchBulk = useCallback(() => {
    const request = ++bulkRequestRef.current;
    return api.bulkState(codeId).then(
      (b) => {
        if (request !== bulkRequestRef.current) return;
        setBulk(b);
        setBulkError(null);
      },
      (err) => {
        if (request === bulkRequestRef.current) setBulkError(errorDetail(err));
      }
    );
  }, [codeId]);

  useEffect(() => {
    const requests = requestRef;
    const bulkRequests = bulkRequestRef;
    fetchReview();
    fetchBulk();
    return () => {
      requests.current++;
      bulkRequests.current++;
    };
  }, [fetchReview, fetchBulk, codebook, refreshKey]);

  // Only the newest spot-check request may set it, so a response from before a verdict can't
  // overwrite the patched row.
  const spotRequestRef = useRef(0);
  const fetchSpotCheck = useCallback(() => {
    if (spotRunId === null) return;
    const request = ++spotRequestRef.current;
    api.spotCheck(codeId).then(
      (drawn) => {
        if (request !== spotRequestRef.current) return;
        setSpotCheck(drawn);
        setSpotCheckRunId(spotRunId);
        setSpotCheckError(null);
      },
      (err) => {
        if (request === spotRequestRef.current) setSpotCheckError(errorDetail(err));
      }
    );
  }, [codeId, spotRunId]);

  useEffect(() => {
    const requests = spotRequestRef;
    fetchSpotCheck();
    return () => {
      requests.current++;
    };
  }, [fetchSpotCheck, codebook, refreshKey, spotRetry]);

  // The header's corrections render only once the review, bulk state and overview have loaded, so
  // each new seq scrolls the first time the section exists.
  useEffect(() => {
    if (correctionsSeq === 0 || scrolledCorrectionsSeq.current === correctionsSeq) return;
    if (!correctionsRef.current) return;
    scrolledCorrectionsSeq.current = correctionsSeq;
    correctionsRef.current.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [correctionsSeq, showCorrections, data, bulk, overview, deckStage]);

  /** A deck or below-threshold row changed: patch it in place, so the current card stays, and
   * refetch in the background for the unlock, the code list and the other sections. */
  const rowChanged = useCallback(
    (row: Row, action: VerdictAction | null) => {
      patches.current.set(row.highlight_id, { row, seq: ++patchSeq.current });
      const patch = (rows: Row[]) => rows.map((r) => (r.highlight_id === row.highlight_id ? row : r));
      setData((prev) => prev && { ...prev, deck: patch(prev.deck), deck_below: patch(prev.deck_below) });
      if (action !== null && isVerdict(action, row)) {
        addToSession(codeId, row.highlight_id);
        setSessionCount(sessionIds(codeId).size);
      }
      fetchReview();
      fetchBulk();
      onChanged();
    },
    [codeId, fetchReview, fetchBulk, onChanged]
  );

  /** A verdict on the Tagged page (a band, the tagged list or a correction): patch the
   * spot-check in place, count it in the session, and refresh the header and code list. */
  function taggedRowChanged(row: Row, action: VerdictAction | null) {
    setSpotCheck((prev) => prev && mapSpotRows(prev, (rows) => replaceRow(rows, row)));
    if (action !== null && isVerdict(action, row)) {
      addToSession(codeId, row.highlight_id);
      setSessionCount(sessionIds(codeId).size);
    }
    fetchReview();
    fetchBulk();
    fetchSpotCheck();
    onChanged();
  }

  async function unmarkFacilitator(highlightId: number) {
    await api.setFacilitator([highlightId], false);
    await Promise.all([fetchReview(), fetchBulk()]);
    fetchSpotCheck();
    onChanged();
  }

  async function bulkChanged() {
    await fetchBulk();
    onBulkChanged();
  }

  async function markComplete() {
    const shown = spotCheck ? [...spotCheck.bands.flatMap((b) => b.rows), ...spotCheck.below_threshold] : [];
    await api.markComplete(codeId, null, shown.map((r) => r.highlight_id));
    await bulkChanged();
  }

  function retrySpotCheck() {
    setSpotCheckError(null);
    setSpotRetry((n) => n + 1);
  }

  async function reopen() {
    await api.reopenCode(codeId);
    await bulkChanged();
  }

  async function dismissed() {
    setShowCorrections(false);
    await bulkChanged();
  }

  /** A change in the proposal panel. Its rows carry no deck fields (source), so only the verdict
   * fields, or for a chip (`action` null) the other codes, are laid over a deck or spot-check row;
   * otherwise the deck's rule applies. */
  function proposalRowChanged(row: Row, action: VerdictAction | null) {
    const verdict: Partial<Row> =
      action === null
        ? { other_codes: row.other_codes }
        : {
            human: row.human,
            final: row.final,
            edge_case: row.edge_case,
            starred: row.starred,
            facilitator: row.facilitator,
          };
    const patch = (rows: Row[]) => rows.map((r) => (r.highlight_id === row.highlight_id ? { ...r, ...verdict } : r));
    setSpotCheck((prev) => prev && mapSpotRows(prev, patch));
    fetchSpotCheck();
    const shown = data ? [...data.deck, ...data.deck_below].find((r) => r.highlight_id === row.highlight_id) : undefined;
    if (shown) {
      rowChanged({ ...shown, ...verdict }, action);
      return;
    }
    if (action !== null && isVerdict(action, row)) {
      addToSession(codeId, row.highlight_id);
      setSessionCount(sessionIds(codeId).size);
    }
    fetchReview();
    fetchBulk();
    onChanged();
  }

  function checkDrift(rewrite = false) {
    onSessionEnd(codeId, sessionIds(codeId).size, rewrite);
    clearSession(codeId);
    setSessionCount(0);
  }

  if (error && !data) return <p className="error">{error}</p>;
  if (!data) return <p className="muted">Loading review…</p>;

  const liveBulk = run?.summary?.kind === "bulk" && run.summary.code_id === codeId ? run : null;
  const otherCodes = activeCodes.filter((c) => c.id !== codeId);
  const family = codebook.codes.find((p) => p.id === codeId || p.children.some((c) => c.id === codeId));
  const code = family && (family.id === codeId ? family : family.children.find((c) => c.id === codeId));
  const complete = overview?.complete ?? bulk?.complete ?? false;

  const proposalPanel = (
    <ProposalPanel
      proposals={proposals}
      drift={drift}
      stage={stage}
      onUpdated={onProposalUpdated}
      onRefresh={() => onProposalsRefresh(codeId)}
      onDecided={() => onProposalDecided(codeId)}
      onRowChanged={proposalRowChanged}
      activeCodes={activeCodes}
    />
  );

  return (
    <div className="review">
      {code && overview && bulk ? (
        <CodeHeader
          code={code}
          stage={stage}
          overview={overview}
          unlock={bulk.unlock}
          sessionCount={sessionCount}
          onCheckDrift={() => checkDrift()}
          onRewrite={() => checkDrift(true)}
          onEdited={onEdited}
          run={run}
          bulkRun={liveBulk ?? bulk.run}
          bulkState={bulk.state}
          bulkUnanswered={bulk.totals?.unanswered ?? 0}
          onStartRun={onStartRun}
          onStartBulk={onStartBulk}
          onResumeBulk={onResumeBulk}
          onBulkChanged={bulkChanged}
          onMarkComplete={markComplete}
          markCompleteHint={
            spotCheck !== null
              ? null
              : spotCheckError !== null
                ? { disabled: false, title: "The spot-check didn't load, so no spot-check will be recorded." }
                : { disabled: true, title: "Waiting for the spot-check to load" }
          }
          onReopen={reopen}
          onToggleCorrections={() => setShowCorrections((open) => !open)}
          correctionsOpen={!deckStage && showCorrections}
          corrections={
            <div ref={correctionsRef} className="corrections-anchor">
              <TaggedCorrections
                codeId={codeId}
                activeCodes={activeCodes}
                threshold={code.threshold}
                onRowChanged={taggedRowChanged}
                onDismissed={dismissed}
              />
            </div>
          }
        >
          {proposalPanel}
        </CodeHeader>
      ) : (
        <>
          <h2>{data.code.name}</h2>
          {proposalPanel}
        </>
      )}
      {bulkError && <p className="error">{bulkError}</p>}
      {error && <p className="error">{error}</p>}
      {spotRunId !== null && (
        <TaggedView
          codeId={codeId}
          activeCodes={activeCodes}
          spotCheck={spotCheck}
          spotCheckError={spotCheck === null ? spotCheckError : null}
          onRetrySpotCheck={retrySpotCheck}
          complete={complete}
          onRowChanged={taggedRowChanged}
        />
      )}
      {family && (
        <details
          className="family-note-panel"
          open={noteOpen}
          onToggle={(e) => {
            const isOpen = e.currentTarget.open;
            setNoteOpen(isOpen);
            if (isOpen) setNoteMounted(true);
          }}
        >
          <summary>Early themes and questions</summary>
          {noteMounted && <FamilyNote codeId={family.id} open={noteOpen} />}
        </details>
      )}
      {deckStage && (
        <ReviewDeck
          codeId={codeId}
          threshold={data.code.threshold}
          deck={data.deck}
          below={data.deck_below}
          otherCodes={otherCodes}
          sessionCount={sessionCount}
          onRowChanged={rowChanged}
          onCheckDrift={() => checkDrift()}
          onFindMore={() => onStartRun(codeId)}
          findMoreBlocked={run?.status === "running" ? "Another run is running" : null}
        />
      )}
      {data.facilitator.length > 0 && (
        <details className="facilitator-turns">
          <summary>Facilitator turns ({data.facilitator.length})</summary>
          <p className="muted">
            Left out of every code's review, sample runs, Find more, agreement and Jev's examples.
          </p>
          <ul>
            {data.facilitator.map((r) => (
              <FacilitatorRow key={r.highlight_id} row={r} onUnmark={unmarkFacilitator} />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function FacilitatorRow({ row, onUnmark }: { row: Row; onUnmark: (highlightId: number) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function unmark() {
    setBusy(true);
    setError(null);
    try {
      await onUnmark(row.highlight_id);
    } catch (err) {
      setError(errorDetail(err));
      setBusy(false);
    }
  }

  return (
    <li className="facilitator-row">
      <div className="hl-meta">
        <span>#{row.highlight_id}</span>
        <span>conv {row.conversation_id ?? "—"}</span>
      </div>
      <p className="hl-text clamped">{row.text}</p>
      <button onClick={unmark} disabled={busy}>
        Not a facilitator turn
      </button>
      {error && <p className="error">{error}</p>}
    </li>
  );
}
