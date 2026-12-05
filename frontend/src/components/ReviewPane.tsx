import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorDetail } from "../lib/api";
import type { BulkState, Codebook, CodeOut, Proposal, ReviewData, Row, RowSource, RunStatus, SpotCheck } from "../lib/types";
import BulkBar from "./BulkBar";
import BulkTaggingPanel from "./BulkTaggingPanel";
import BulkTaggingView, { type RenderRows } from "./BulkTaggingView";
import { patchJudged } from "../lib/rows";
import FamilyNote from "./FamilyNote";
import ProposalPanel, { type DriftState } from "./ProposalPanel";

/** Leaving a code's view with at least this many new judgments ends the review session. */
export const SESSION_END_MIN_JUDGMENTS = 5;

interface Props {
  codeId: number;
  /** The current codebook; a new object (after an edit) triggers a refetch. */
  codebook: Codebook;
  activeCodes: CodeOut[];
  /** Bumped when a run finishes, so the review data is refetched. */
  refreshKey: number;
  /** The newest run, polled by App while it runs. */
  run: RunStatus | null;
  /** Starts a find-more run for the code; throws the api error (e.g. a 409). */
  onFindMore: (codeId: number) => Promise<void>;
  /** Judges the code's current sample highlights again, for this code only. */
  onRescoreSample: (codeId: number) => Promise<void>;
  /** Starts a bulk run for the code; throws the api error (e.g. a 409 while locked). */
  onStartBulk: (codeId: number) => Promise<void>;
  /** Resumes an interrupted bulk run; throws the api error. */
  onResumeBulk: (runId: number) => Promise<void>;
  /** Called after any judgment or status change, so the code list can refresh agreement. */
  onChanged: () => void;
  /** Ends a review session: "Done reviewing", or leaving the code after enough new judgments. */
  onSessionEnd: (codeId: number, judgments: number) => void;
  onNoteSaved: (codeId: number, text: string) => void;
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
  /** Bumped when the code list's corrections flag is clicked for this code; above 0 opens the list. */
  correctionsSeq: number;
}

type Section = "found" | "below_threshold" | "random" | "spot_check" | "above" | "corrections";

/** A row marked as a facilitator turn in this view: it keeps its place, with an undo line. */
interface JustMarked {
  section: Section;
  index: number;
  row: Row;
}

export interface Judged {
  codeId: number;
  highlightIds: number[];
  applied: boolean;
  /** Set by a star, which also applies the code. */
  starred?: boolean;
}

function formatPercent(p: number | null): string {
  return p === null ? "—" : `${Math.round(p * 100)}%`;
}

const SOURCE_LABELS: Record<RowSource, { label: string; title: string }> = {
  sample: { label: "sample", title: "From the latest sample run" },
  search: { label: "search", title: "A similarity pick from Find more" },
  random: { label: "random", title: "A random pick from Find more" },
  bulk: { label: "bulk", title: "From the code's bulk run" },
};

function formatNumber(x: number | null, digits = 2): string {
  return x === null ? "—" : x.toFixed(digits);
}

export default function ReviewPane({
  codeId,
  codebook,
  activeCodes,
  refreshKey,
  run,
  onFindMore,
  onRescoreSample,
  onStartBulk,
  onResumeBulk,
  onChanged,
  onSessionEnd,
  onNoteSaved,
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
  const [findMoreError, setFindMoreError] = useState<string | null>(null);
  const [startingFindMore, setStartingFindMore] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  // Distinct highlights judged for this code (not other codes) since it was opened.
  const [sessionJudged, setSessionJudged] = useState<Set<number>>(new Set());
  const sessionCount = sessionJudged.size;
  const [noteOpen, setNoteOpen] = useState(false);
  // The note stays mounted once opened, so a save still in flight when collapsed can report.
  const [noteMounted, setNoteMounted] = useState(false);
  const [belowOpen, setBelowOpen] = useState(false);
  // A proposal's disagreements, outlined after "Based on N disagreements" is clicked.
  const [flagged, setFlagged] = useState<Set<number>>(new Set());
  // A new object per click, so clicking again scrolls again.
  const [scrollTarget, setScrollTarget] = useState<{ id: number } | null>(null);
  const [flagMessage, setFlagMessage] = useState<string | null>(null);
  const [justMarked, setJustMarked] = useState<Map<number, JustMarked>>(new Map());
  const [bulk, setBulk] = useState<BulkState | null>(null);
  const [bulkError, setBulkError] = useState<string | null>(null);
  // The spot-check and the bulk run it was drawn from; it is dropped once that run is no longer current.
  const [spotCheck, setSpotCheck] = useState<SpotCheck | null>(null);
  const [spotCheckRunId, setSpotCheckRunId] = useState<number | null>(null);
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
  // Highlights the Bulk view lists, so a review refetch keeps their selection.
  const bulkShownRef = useRef<Set<number>>(new Set());
  const onBulkShownChange = useCallback((ids: number[]) => {
    bulkShownRef.current = new Set(ids);
  }, []);

  useEffect(() => {
    if (scrollTarget === null) return;
    document.getElementById(`hl-${scrollTarget.id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [scrollTarget]);

  // App remounts this component per code (key={codeId}), so unmounting means leaving the code.
  const sessionRef = useRef({ codeId, count: 0, onSessionEnd, bulkRunning: false });
  const bulkRunning = bulk?.state === "running";
  useEffect(() => {
    sessionRef.current = { codeId, count: sessionCount, onSessionEnd, bulkRunning };
  }, [codeId, sessionCount, onSessionEnd, bulkRunning]);
  useEffect(() => {
    const session = sessionRef;
    return () => {
      const { codeId: id, count, onSessionEnd: end, bulkRunning: running } = session.current;
      // Leaving a code mid bulk run is checking on the run, not ending a review.
      if (count >= SESSION_END_MIN_JUDGMENTS && !running) end(id, count);
    };
  }, []);

  // Only the newest review request may set data, so a slow older response can't overwrite it.
  const requestRef = useRef(0);
  const fetchReview = useCallback(() => {
    const request = ++requestRef.current;
    return api.review(codeId).then(
      (d) => {
        if (request !== requestRef.current) return;
        setData(d);
        setError(null);
        const shown = new Set([...d.found, ...d.below_threshold, ...d.random].map((r) => r.highlight_id));
        for (const id of bulkShownRef.current) shown.add(id);
        setSelected((prev) => {
          const kept = [...prev].filter((id) => shown.has(id));
          return kept.length === prev.size ? prev : new Set(kept);
        });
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

  /** `judged` is the code and highlights of a judgment just written, or null for a status change. */
  const afterChange = useCallback(
    async (judged: Judged | null) => {
      if (judged && judged.codeId === codeId) {
        setSessionJudged((prev) => new Set([...prev, ...judged.highlightIds]));
      }
      if (judged) {
        setSpotCheck((prev) =>
          prev && {
            above: patchJudged(prev.above, judged, codeId),
            below: patchJudged(prev.below, judged, codeId),
          }
        );
      }
      await Promise.all([fetchReview(), fetchBulk()]);
      onChanged();
    },
    [codeId, fetchReview, fetchBulk, onChanged]
  );

  async function markFacilitator(row: Row, section: Section, index: number) {
    await api.setFacilitator([row.highlight_id], true);
    setJustMarked((prev) => new Map(prev).set(row.highlight_id, { section, index, row }));
    await afterChange(null);
  }

  async function unmarkFacilitator(highlightId: number) {
    await api.setFacilitator([highlightId], false);
    setJustMarked((prev) => {
      const next = new Map(prev);
      next.delete(highlightId);
      return next;
    });
    await afterChange(null);
  }

  async function afterBulk(judged: Judged | null) {
    await afterChange(judged);
    setSelected(new Set());
  }

  async function findMore(rescore = false) {
    setStartingFindMore(true);
    setFindMoreError(null);
    try {
      await (rescore ? onRescoreSample(codeId) : onFindMore(codeId));
    } catch (err) {
      setFindMoreError(errorDetail(err));
    } finally {
      setStartingFindMore(false);
    }
  }

  async function startBulk(id: number) {
    try {
      await onStartBulk(id);
      onBulkChanged();
    } finally {
      await fetchBulk();
    }
  }

  async function resumeBulk(runId: number) {
    try {
      await onResumeBulk(runId);
      onBulkChanged();
    } finally {
      await fetchBulk();
    }
  }

  async function cancelBulk(runId: number) {
    await api.cancelRun(runId);
  }

  async function loadSpotCheck() {
    const runId = bulk?.run?.id ?? null;
    const drawn = await api.spotCheck(codeId);
    setSpotCheck(drawn);
    setSpotCheckRunId(runId);
  }

  async function bulkChanged() {
    await fetchBulk();
    onBulkChanged();
  }

  function showDisagreements(ids: number[]) {
    setFlagged(new Set(ids));
    const wanted = new Set(ids);
    const shown = data ? [...data.found, ...data.below_threshold, ...data.random] : [];
    const first = shown.find((r) => wanted.has(r.highlight_id));
    if (!first) {
      setFlagMessage("None of these highlights are in this review.");
      return;
    }
    const inView = shown.filter((r) => wanted.has(r.highlight_id)).length;
    setFlagMessage(inView < ids.length ? `${inView} of ${ids.length} disagreements are in this review.` : null);
    if (data?.below_threshold.some((r) => wanted.has(r.highlight_id))) setBelowOpen(true);
    setScrollTarget({ id: first.highlight_id });
  }

  function endSession() {
    onSessionEnd(codeId, sessionCount);
    setSessionJudged(new Set());
  }

  function toggle(id: number) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function toggleAll(rows: Row[], on: boolean) {
    setSelected((prev) => {
      const next = new Set(prev);
      for (const r of rows) {
        if (on) next.add(r.highlight_id);
        else next.delete(r.highlight_id);
      }
      return next;
    });
  }

  if (error && !data) return <p className="error">{error}</p>;
  if (!data) return <p className="muted">Loading review…</p>;

  const a = data.agreement;
  const anyRunning = run?.status === "running";
  const findingMore = anyRunning && run?.scope_code_id === codeId;
  const rescoring = anyRunning && run?.summary?.rescore_of != null && run.summary.code_id === codeId;
  const findMoreCount = data.find_more_run_ids.length;
  // Matches the backend's find-more refusal: a done current bulk run with no unanswered highlights.
  const bulkDone = bulk?.state === "done" && (bulk.totals?.unanswered ?? 0) === 0;
  const liveBulk = run?.summary?.kind === "bulk" && run.summary.code_id === codeId ? run : null;
  const otherCodes = activeCodes.filter((c) => c.id !== codeId);
  const rowProps = {
    codeId,
    otherCodes,
    selected,
    flagged,
    justMarked,
    onToggle: toggle,
    onJudged: afterChange,
    onUnstarred: async (highlightId: number) => {
      const unstar = (rows: Row[]) =>
        rows.map((r) => (r.highlight_id === highlightId ? { ...r, starred: false } : r));
      setSpotCheck((prev) => prev && { above: unstar(prev.above), below: unstar(prev.below) });
      await afterChange(null);
    },
    onFacilitator: markFacilitator,
    onUndoFacilitator: unmarkFacilitator,
  };
  const renderBulkRows: RenderRows = (title, section, rows, empty) => (
    <RowList
      title={title}
      section={section}
      rows={rows.filter((r) => !justMarked.has(r.highlight_id))}
      empty={empty}
      onToggleAll={toggleAll}
      {...rowProps}
    />
  );
  const showBulkView = bulk !== null && (bulk.state === "done" || bulk.state === "interrupted" || bulk.state === "stale");
  const corrections = bulk?.corrections;
  const facilitatorRows = data.facilitator.filter((r) => !justMarked.has(r.highlight_id));
  const family = codebook.codes.find((p) => p.id === codeId || p.children.some((c) => c.id === codeId));

  return (
    <div className="review">
      <header className="review-header">
        <div>
          <h2>{data.code.name}</h2>
          <div className="review-meta">
            <span>Threshold {data.code.threshold}</span>
            <span title="Highlights with both a human and an AI judgment">
              n={a.n} · match {formatPercent(a.percent_match)} · κ {formatNumber(a.kappa)}
            </span>
            <span>{data.sample_run_id === null ? "No sample run yet" : `Sample run #${data.sample_run_id}`}</span>
            {findMoreCount > 0 && (
              <span title={`Runs ${data.find_more_run_ids.join(", ")}`}>
                {findMoreCount} find-more run{findMoreCount === 1 ? "" : "s"}
              </span>
            )}
          </div>
          <div className="find-more">
            <button
              onClick={() => findMore()}
              disabled={startingFindMore || anyRunning || bulkDone}
              title={
                bulkDone
                  ? "every highlight already has a Jev call"
                  : anyRunning && !findingMore
                    ? "Another run is running"
                    : undefined
              }
            >
              Find more for this code
            </button>{" "}
            <button
              onClick={() => findMore(true)}
              disabled={startingFindMore || anyRunning || data.sample_run_id === null}
              title={
                anyRunning && !rescoring
                  ? "Another run is running"
                  : "Ask Jev about this code again on the sample's highlights, under the current definition. Your verdicts stay."
              }
            >
              Rerun sample for this code
            </button>
            {findingMore && run && (
              <span className="muted">
                {" "}
                Finding more… {run.requests} requests
                {run.summary?.codes?.[String(codeId)] && `, ${run.summary.codes[String(codeId)].positives} positives`}
              </span>
            )}
            {rescoring && run && (
              <span className="muted">
                {" "}
                Rerunning sample… {run.requests} requests
              </span>
            )}
            {findMoreError && <p className="error">{findMoreError}</p>}
          </div>
          <BulkTaggingPanel
            codeId={codeId}
            state={bulk}
            run={liveBulk ?? bulk?.run ?? null}
            anyRunning={anyRunning}
            onStart={startBulk}
            onCancel={cancelBulk}
            onResume={resumeBulk}
          />
          {corrections && corrections.count > 0 && (
            <button
              className={`corrections-flag${corrections.warn ? " warn" : ""}`}
              onClick={() => setShowCorrections(true)}
              title="Verdicts that overturned Jev's call; click to list them"
            >
              ⚑ {corrections.count} corrections since bulk run
            </button>
          )}
          {bulkError && <p className="error">{bulkError}</p>}
        </div>
        <div className="session">
          <span title="Highlights judged since this code was opened">{sessionCount} judged this session</span>
          <button onClick={endSession} disabled={sessionCount === 0}>
            Done reviewing
          </button>
        </div>
      </header>
      {error && <p className="error">{error}</p>}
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
          <summary>Family notes: {family.name}</summary>
          {noteMounted && (
            <FamilyNote
              codeId={family.id}
              open={noteOpen}
              onSaved={(note) => onNoteSaved(note.code_id, note.text)}
            />
          )}
        </details>
      )}
      <ProposalPanel
        proposals={proposals}
        drift={drift}
        onUpdated={onProposalUpdated}
        onRefresh={() => onProposalsRefresh(codeId)}
        onDecided={() => onProposalDecided(codeId)}
        onShowDisagreements={showDisagreements}
        onJudged={afterChange}
      />
      {flagMessage && <p className="muted">{flagMessage}</p>}
      {showBulkView && bulk && (
        <BulkTaggingView
          codeId={codeId}
          bulk={bulk}
          spotCheck={spotCheck}
          onLoadSpotCheck={loadSpotCheck}
          showCorrections={showCorrections}
          onCloseCorrections={() => setShowCorrections(false)}
          onBulkChanged={bulkChanged}
          onShownChange={onBulkShownChange}
          renderRows={renderBulkRows}
        />
      )}
      {selected.size > 0 && (
        <BulkBar
          codeId={codeId}
          selectedIds={[...selected]}
          activeCodes={activeCodes}
          onDone={afterBulk}
          onClear={() => setSelected(new Set())}
        />
      )}
      <RowList
        title="Found"
        section="found"
        rows={data.found}
        empty="Nothing found yet."
        onToggleAll={toggleAll}
        {...rowProps}
      />
      {data.below_threshold.length > 0 && (
        <details className="below-threshold" open={belowOpen} onToggle={(e) => setBelowOpen(e.currentTarget.open)}>
          <summary>Below threshold ({data.below_threshold.length})</summary>
          <RowList
            title="Below threshold"
            section="below_threshold"
            rows={data.below_threshold}
            empty=""
            onToggleAll={toggleAll}
            {...rowProps}
          />
        </details>
      )}
      <div className="divider">Random sample</div>
      <RowList
        title="Random sample"
        section="random"
        rows={data.random}
        empty="No random sample."
        onToggleAll={toggleAll}
        {...rowProps}
      />
      {facilitatorRows.length > 0 && (
        <details className="facilitator-turns">
          <summary>Facilitator turns ({facilitatorRows.length})</summary>
          <p className="muted">
            Left out of every code's review, sample runs, Find more, agreement and Jev's examples.
          </p>
          <ul>
            {facilitatorRows.map((r) => (
              <FacilitatorRow key={r.highlight_id} row={r} onUnmark={unmarkFacilitator} />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

interface RowListProps {
  title: string;
  section: Section;
  rows: Row[];
  empty: string;
  codeId: number;
  otherCodes: CodeOut[];
  selected: Set<number>;
  flagged: Set<number>;
  justMarked: Map<number, JustMarked>;
  onToggle: (id: number) => void;
  onToggleAll: (rows: Row[], on: boolean) => void;
  onJudged: (judged: Judged) => Promise<void>;
  onUnstarred: (highlightId: number) => Promise<void>;
  onFacilitator: (row: Row, section: Section, index: number) => Promise<void>;
  onUndoFacilitator: (highlightId: number) => Promise<void>;
}

type ListItem = { kind: "row"; row: Row; index: number } | { kind: "marked"; row: Row };

function RowList({
  title,
  section,
  rows,
  empty,
  onToggleAll,
  justMarked,
  onFacilitator,
  onUndoFacilitator,
  ...rowProps
}: RowListProps) {
  const items: ListItem[] = rows.map((row, index) => ({ kind: "row", row, index }));
  const marked = [...justMarked.values()].filter((m) => m.section === section).sort((a, b) => a.index - b.index);
  for (const m of marked) items.splice(Math.min(m.index, items.length), 0, { kind: "marked", row: m.row });
  if (items.length === 0) return <p className="muted">{empty}</p>;
  const allOn = rows.length > 0 && rows.every((r) => rowProps.selected.has(r.highlight_id));
  return (
    <div className="row-list">
      <label className="select-all">
        <input type="checkbox" checked={allOn} onChange={(e) => onToggleAll(rows, e.target.checked)} /> Select all{" "}
        {title.toLowerCase()} ({rows.length})
      </label>
      <ul>
        {items.map((item) =>
          item.kind === "row" ? (
            <HighlightRow
              key={item.row.highlight_id}
              row={item.row}
              onFacilitator={() => onFacilitator(item.row, section, item.index)}
              {...rowProps}
            />
          ) : (
            <MarkedLine key={item.row.highlight_id} row={item.row} onUndo={onUndoFacilitator} />
          )
        )}
      </ul>
    </div>
  );
}

function MarkedLine({ row, onUndo }: { row: Row; onUndo: (highlightId: number) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function undo() {
    setBusy(true);
    setError(null);
    try {
      await onUndo(row.highlight_id);
    } catch (err) {
      setError(errorDetail(err));
      setBusy(false);
    }
  }

  return (
    <li className="marked-line">
      <span>#{row.highlight_id} marked as a facilitator turn.</span>{" "}
      <button onClick={undo} disabled={busy}>
        Undo
      </button>
      {error && <p className="error">{error}</p>}
    </li>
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

interface HighlightRowProps {
  row: Row;
  codeId: number;
  otherCodes: CodeOut[];
  selected: Set<number>;
  flagged: Set<number>;
  onToggle: (id: number) => void;
  onJudged: (judged: Judged) => Promise<void>;
  onUnstarred: (highlightId: number) => Promise<void>;
  onFacilitator: () => Promise<void>;
}

function HighlightRow({
  row,
  codeId,
  otherCodes,
  selected,
  flagged,
  onToggle,
  onJudged,
  onUnstarred,
  onFacilitator,
}: HighlightRowProps) {
  const [expanded, setExpanded] = useState(false);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function judge(targetCodeId: number, applied: boolean) {
    setBusy(true);
    setError(null);
    try {
      await api.judge({ code_id: targetCodeId, highlight_ids: [row.highlight_id], applied });
      setPicking(false);
      await onJudged({ codeId: targetCodeId, highlightIds: [row.highlight_id], applied });
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  async function star() {
    setBusy(true);
    setError(null);
    try {
      await api.star(codeId, row.highlight_id, !row.starred);
      if (row.starred) await onUnstarred(row.highlight_id);
      else await onJudged({ codeId, highlightIds: [row.highlight_id], applied: true, starred: true });
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  async function markFacilitator() {
    setBusy(true);
    setError(null);
    try {
      await onFacilitator();
    } catch (err) {
      setError(errorDetail(err));
      setBusy(false);
    }
  }

  const applied = row.other_codes.filter((c) => c.final === true);
  const appliedIds = new Set(applied.map((c) => c.code_id));
  const pickable = otherCodes.filter((c) => !appliedIds.has(c.id));
  const finalClass = row.final === true ? " final-yes" : row.final === false ? " final-no" : "";

  return (
    <li
      id={`hl-${row.highlight_id}`}
      className={`hl-row${finalClass}${flagged.has(row.highlight_id) ? " disagreement" : ""}`}
    >
      <input
        type="checkbox"
        checked={selected.has(row.highlight_id)}
        onChange={() => onToggle(row.highlight_id)}
        aria-label={`Select highlight ${row.highlight_id}`}
      />
      <div className="hl-body">
        <div className="hl-meta">
          <span>#{row.highlight_id}</span>
          <span>conv {row.conversation_id ?? "—"}</span>
          <span title="AI probability">AI {formatNumber(row.ai_probability)}</span>
          <span title="Your judgment">
            Human {row.human === "applied" ? "✓" : row.human === "not_applied" ? "✗" : "—"}
          </span>
          <span>{row.status}</span>
          {row.source && (
            <span className={`source source-${row.source}`} title={SOURCE_LABELS[row.source].title}>
              {SOURCE_LABELS[row.source].label}
            </span>
          )}
        </div>
        <p
          className={`hl-text${expanded ? "" : " clamped"}`}
          onClick={() => setExpanded((e) => !e)}
          title={expanded ? "Click to collapse" : "Click to expand"}
        >
          {row.text}
        </p>
        <div className="hl-codes">
          {applied.map((c) => (
            <span key={c.code_id} className="chip">
              {c.name}
              <button onClick={() => judge(c.code_id, false)} disabled={busy} aria-label={`Remove ${c.name}`}>
                ×
              </button>
            </span>
          ))}
          {picking ? (
            <select
              value=""
              disabled={busy}
              onChange={(e) => {
                if (e.target.value) judge(Number(e.target.value), true);
              }}
              onBlur={() => setPicking(false)}
              autoFocus
              aria-label="Apply another code"
            >
              <option value="">Pick a code…</option>
              {pickable.map((c) => (
                <option key={c.id} value={String(c.id)}>
                  {c.name}
                </option>
              ))}
            </select>
          ) : (
            <button className="add-code" onClick={() => setPicking(true)} disabled={busy}>
              + code
            </button>
          )}
        </div>
        {error && <p className="error">{error}</p>}
      </div>
      <div className="hl-actions">
        <button
          className={`star${row.starred ? " on" : ""}`}
          onClick={star}
          disabled={busy}
          title={
            row.starred
              ? "Starred as a good example; click to unstar (the accept stays)"
              : "Star as a good example of this code (up to 5): accepts it, and Jev always sees it as one that fits"
          }
          aria-pressed={row.starred}
        >
          {row.starred ? "★" : "☆"}
        </button>
        <button
          className={`accept${row.human === "applied" ? " on" : ""}`}
          onClick={() => judge(codeId, true)}
          disabled={busy}
          title="Accept: this code applies"
        >
          ✓
        </button>
        <button
          className={`reject${row.human === "not_applied" ? " on" : ""}`}
          onClick={() => judge(codeId, false)}
          disabled={busy}
          title="Reject: this code does not apply"
        >
          ✗
        </button>
        <button
          className="facilitator"
          onClick={markFacilitator}
          disabled={busy}
          title="Facilitator turn: leave this highlight out of tagging for every code"
        >
          Facilitator
        </button>
      </div>
    </li>
  );
}
