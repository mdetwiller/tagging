import { useEffect, useState, type ReactNode } from "react";
import { api, errorDetail } from "../lib/api";
import type { BulkHighlightsPage, BulkState, Row, SpotCheck } from "../lib/types";

/** Renders one list of review rows with the review's own controls. */
export type RenderRows = (title: string, section: "spot_check" | "above" | "corrections", rows: Row[], empty: string) => ReactNode;

interface Props {
  codeId: number;
  bulk: BulkState;
  spotCheck: SpotCheck | null;
  onLoadSpotCheck: () => Promise<void>;
  showCorrections: boolean;
  onCloseCorrections: () => void;
  /** After Mark complete, Reopen or Dismiss: refetches the bulk state and the code list's overview. */
  onBulkChanged: () => Promise<void>;
  /** Reports the highlight ids the view lists, so the review keeps their selection. */
  onShownChange: (ids: number[]) => void;
  renderRows: RenderRows;
}

function n(x: number): string {
  return x.toLocaleString();
}

export default function BulkTaggingView({
  codeId,
  bulk,
  spotCheck,
  onLoadSpotCheck,
  showCorrections,
  onCloseCorrections,
  onBulkChanged,
  onShownChange,
  renderRows,
}: Props) {
  const [page, setPage] = useState(0);
  const [above, setAbove] = useState<BulkHighlightsPage | null>(null);
  const [corrections, setCorrections] = useState<Row[] | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const stale = bulk.state === "stale";

  // `bulk` is refetched after every change, so the lists follow judgments and completion.
  useEffect(() => {
    if (stale) return;
    let cancelled = false;
    api.bulkHighlights(codeId, page).then(
      (p) => {
        if (!cancelled) setAbove(p);
      },
      (err) => {
        if (!cancelled) setError(errorDetail(err));
      }
    );
    return () => {
      cancelled = true;
    };
  }, [codeId, page, bulk, stale]);

  useEffect(() => {
    if (!showCorrections) return;
    let cancelled = false;
    api.bulkCorrections(codeId).then(
      (c) => {
        if (!cancelled) setCorrections(c.rows);
      },
      (err) => {
        if (!cancelled) setError(errorDetail(err));
      }
    );
    return () => {
      cancelled = true;
    };
  }, [codeId, showCorrections, bulk]);

  const correctionRows = showCorrections ? (corrections ?? []) : [];
  const spotRows = spotCheck ? [...spotCheck.bands.flatMap((b) => b.rows), ...spotCheck.below_threshold] : [];
  // A spot-checked highlight shows only in the spot-check, so no row's DOM id repeats.
  const spotIds = new Set(spotRows.map((r) => r.highlight_id));
  const aboveRows = stale ? [] : (above?.rows ?? []).filter((r) => !spotIds.has(r.highlight_id));
  const shownKey = [...spotRows, ...aboveRows, ...correctionRows].map((r) => r.highlight_id).join(",");
  useEffect(() => {
    onShownChange(shownKey === "" ? [] : shownKey.split(",").map(Number));
  }, [shownKey, onShownChange]);

  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  const markComplete = () =>
    act(async () => {
      await api.markComplete(codeId, note.trim() || null, spotRows.map((r) => r.highlight_id));
      setNote("");
      await onBulkChanged();
    });
  const reopen = () =>
    act(async () => {
      await api.reopenCode(codeId);
      await onBulkChanged();
    });
  const dismiss = () =>
    act(async () => {
      await api.dismissFlag(codeId);
      onCloseCorrections();
      await onBulkChanged();
    });

  const t = bulk.totals;
  const c = bulk.review_counts;
  const pages = above ? Math.max(1, Math.ceil(above.total / above.page_size)) : 1;
  // Verdicts take rows out of the list, so the last page can empty.
  if (above && above.page === page && page >= pages) setPage(pages - 1);

  return (
    <section className="bulk-view">
      <h3>
        Bulk view
        {bulk.complete && <span className="badge badge-complete">Complete</span>}
      </h3>
      {t && (
        <p className={stale ? "warn" : undefined}>
          {n(t.above)} above threshold, {n(t.below)} below, {n(t.unanswered)} unanswered
          {stale && " (out of date)"}
        </p>
      )}
      <p className="muted">
        Your verdicts: {n(c.human_applied)} applied, {n(c.human_not_applied)} not applied. Jev alone:{" "}
        {n(c.ai_applied)} applied, {n(c.ai_not_applied)} not applied. {n(c.unanswered)} unanswered.
      </p>
      <div className="bulk-actions">
        {!stale && (
          <button onClick={() => act(onLoadSpotCheck)} disabled={busy}>
            Spot-check
          </button>
        )}
        {bulk.state === "done" && !bulk.complete && (
          <>
            <input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Note (optional)"
              aria-label="Completion note"
              disabled={busy}
            />
            <button onClick={markComplete} disabled={busy}>
              Mark complete
            </button>
          </>
        )}
        {bulk.complete && (
          <button onClick={reopen} disabled={busy}>
            Reopen
          </button>
        )}
      </div>
      {error && <p className="error">{error}</p>}
      {showCorrections && (
        <div className="bulk-corrections">
          <h4>Corrections</h4>
          <div className="bulk-actions">
            <button onClick={dismiss} disabled={busy}>
              Dismiss
            </button>
            <button onClick={onCloseCorrections} disabled={busy}>
              Close
            </button>
          </div>
          {corrections === null ? (
            <p className="muted">Loading…</p>
          ) : (
            renderRows("Corrections", "corrections", correctionRows, "No corrections.")
          )}
        </div>
      )}
      {spotCheck && (
        <div className="bulk-spot-check">
          <h4>Spot-check</h4>
          {renderRows("Spot-check", "spot_check", spotRows, "Nothing to spot-check.")}
        </div>
      )}
      {!stale && above && (
        <div className="bulk-above">
          <h4>Above threshold ({n(above.total)})</h4>
          <div className="bulk-actions">
            <button onClick={() => setPage((p) => p - 1)} disabled={page === 0}>
              Previous
            </button>
            <span className="muted">
              Page {page + 1} of {pages}
            </span>
            <button onClick={() => setPage((p) => p + 1)} disabled={page + 1 >= pages}>
              Next
            </button>
          </div>
          {renderRows("Above threshold", "above", aboveRows, "No highlights above threshold without a verdict.")}
        </div>
      )}
    </section>
  );
}
