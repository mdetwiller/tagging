import { useEffect, useState } from "react";
import { api, errorDetail } from "../lib/api";
import { jevSaid, replaceRow, youSaid } from "../lib/rows";
import type { BulkHighlightsPage, Row, SpotCheck } from "../lib/types";
import { verdictOf, type VerdictAction } from "../lib/verdict";
import ClampText from "./ClampText";
import VerdictControl from "./VerdictControl";

/** A verdict given on this page: the row as the backend now holds it, and the action. */
type RowChanged = (row: Row, action: VerdictAction) => void;

interface CorrectionsProps {
  codeId: number;
  threshold: number;
  onRowChanged: RowChanged;
  /** After "Dismiss flag": closes the section and refetches the bulk state and overview. */
  onDismissed: () => Promise<void>;
}

/** The header flag's corrections, opened in place: fetched each time the section opens, then
 * patched locally so a changed verdict stays in view. */
export function TaggedCorrections({ codeId, threshold, onRowChanged, onDismissed }: CorrectionsProps) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.bulkCorrections(codeId).then(
      (c) => {
        if (!cancelled) setRows(c.rows);
      },
      (err) => {
        if (!cancelled) setError(errorDetail(err));
      }
    );
    return () => {
      cancelled = true;
    };
  }, [codeId]);

  async function dismiss() {
    setBusy(true);
    setError(null);
    try {
      await api.dismissFlag(codeId);
      await onDismissed();
    } catch (err) {
      setError(errorDetail(err));
      setBusy(false);
    }
  }

  function changed(next: Row, action: VerdictAction) {
    setRows((prev) => prev && replaceRow(prev, next));
    onRowChanged(next, action);
  }

  return (
    <div className="tagged-corrections">
      <p className="muted">
        Highlights where your verdict now differs from Jev's tag, since the bulk run. Looking at them or dismissing
        them never forces a rerun.
      </p>
      {rows === null && !error && <p className="muted">Loading…</p>}
      {rows?.length === 0 && <p className="muted">No corrections.</p>}
      {rows?.map((row) => (
        <div key={row.highlight_id} className="tray-row">
          <div className="eyebrow">
            You said: {youSaid(row)} · {jevSaid(row, threshold)}
          </div>
          <VerdictControl row={row} codeId={codeId} size="small" onChanged={changed} />
          <ClampText key={row.highlight_id} text={row.text} />
        </div>
      ))}
      <div className="tagged-dismiss">
        <button className="link" onClick={dismiss} disabled={busy}>
          Dismiss flag
        </button>
        <span className="muted">Clears the flag; your verdicts stay.</span>
      </div>
      {error && <p className="error">{error}</p>}
    </div>
  );
}

interface Props {
  codeId: number;
  /** Drawn once per visit (ReviewPane); null while loading. */
  spotCheck: SpotCheck | null;
  spotCheckError: string | null;
  complete: boolean;
  onRowChanged: RowChanged;
}

const judged = (rows: Row[]) => rows.some((r) => verdictOf(r) !== null);

function Caret({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  return (
    <button type="button" className="band-caret" aria-label={open ? "Hide this band" : "Show this band"} aria-expanded={open} onClick={onToggle}>
      <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
        <path
          d={open ? "M4.5 7 L9 11.5 L13.5 7" : "M7 4.5 L11.5 9 L7 13.5"}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    </button>
  );
}

function SpotRow({ row, codeId, onChanged }: { row: Row; codeId: number; onChanged: RowChanged }) {
  return (
    <li className="spot-row">
      <span className="spot-score" title="Jev's score for this code">
        {row.ai_probability === null ? "—" : row.ai_probability.toFixed(2)}
      </span>
      <div className="spot-text">
        <ClampText key={row.highlight_id} text={row.text} />
      </div>
      <VerdictControl row={row} codeId={codeId} size="small" onChanged={onChanged} />
    </li>
  );
}

interface BandProps {
  label: string;
  hint?: string;
  rows: Row[];
  empty: string;
  codeId: number;
  onChanged: RowChanged;
}

/** One score band: its rows at once, with a caret once it has a verdict. Collapsing is manual. */
function Band({ label, hint, rows, empty, codeId, onChanged }: BandProps) {
  const [shut, setShut] = useState(false);
  const done = judged(rows);
  const hidden = done && shut;
  return (
    <section className="band">
      <h4 className="band-label">
        {done ? <span className="band-done">✓</span> : <span className="muted">○</span>}
        <span>{label}</span>
        {hint && <span className="muted">· {hint}</span>}
        {done && <Caret open={!shut} onToggle={() => setShut((s) => !s)} />}
      </h4>
      {!hidden &&
        (rows.length === 0 ? (
          <p className="muted band-empty">{empty}</p>
        ) : (
          <ul className="spot-rows">
            {rows.map((r) => (
              <SpotRow key={r.highlight_id} row={r} codeId={codeId} onChanged={onChanged} />
            ))}
          </ul>
        ))}
    </section>
  );
}

/** The current bulk run's above-threshold highlights with no verdict, paged, opened in place. */
function TaggedList({ codeId, page, onPage, skip, onChanged }: {
  codeId: number;
  page: number;
  onPage: (page: number) => void;
  skip: Set<number>;
  onChanged: RowChanged;
}) {
  const [data, setData] = useState<BulkHighlightsPage | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.bulkHighlights(codeId, page).then(
      (p) => {
        if (!cancelled) {
          setData(p);
          setError(null);
        }
      },
      (err) => {
        if (!cancelled) setError(errorDetail(err));
      }
    );
    return () => {
      cancelled = true;
    };
  }, [codeId, page]);

  function changed(next: Row, action: VerdictAction) {
    setData((prev) => prev && { ...prev, rows: replaceRow(prev.rows, next) });
    onChanged(next, action);
  }

  if (error) return <p className="error">{error}</p>;
  if (!data) return <p className="muted">Loading…</p>;
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  // A spot-checked highlight shows only in its band.
  const rows = data.rows.filter((r) => !skip.has(r.highlight_id));
  return (
    <div className="tagged-list">
      <p className="muted">
        {data.total.toLocaleString()} tagged by Jev and not yet judged.
      </p>
      {rows.length === 0 ? (
        <p className="muted">Nothing on this page.</p>
      ) : (
        <ul className="spot-rows">
          {rows.map((r) => (
            <SpotRow key={r.highlight_id} row={r} codeId={codeId} onChanged={changed} />
          ))}
        </ul>
      )}
      {pages > 1 && (
        <div className="tagged-pages">
          <button className="btn-quiet" onClick={() => onPage(page - 1)} disabled={page === 0}>
            Previous
          </button>
          <span className="muted">
            Page {page + 1} of {pages}
          </span>
          <button className="btn-quiet" onClick={() => onPage(page + 1)} disabled={page + 1 >= pages}>
            Next
          </button>
        </div>
      )}
    </div>
  );
}

/** A Tagged or Finished code's page under the header: a checklist that nudges but never gates,
 * the spot-check's score bands and below-threshold group, and the full tagged list on demand. */
export default function TaggedView({ codeId, spotCheck, spotCheckError, complete, onRowChanged }: Props) {
  const [listOpen, setListOpen] = useState(false);
  const [page, setPage] = useState(0);
  const [aboveTotal, setAboveTotal] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.bulkHighlights(codeId, 0).then(
      (p) => {
        if (!cancelled) setAboveTotal(p.total);
      },
      () => {}
    );
    return () => {
      cancelled = true;
    };
  }, [codeId]);

  const bandsWithRows = spotCheck?.bands.filter((b) => b.rows.length > 0) ?? [];
  const bandsDone = spotCheck !== null && bandsWithRows.every((b) => judged(b.rows));
  const below = spotCheck?.below_threshold ?? [];
  const belowDone = spotCheck !== null && (below.length === 0 || judged(below));
  const spotIds = new Set(
    spotCheck ? [...spotCheck.bands.flatMap((b) => b.rows), ...below].map((r) => r.highlight_id) : []
  );

  const item = (ok: boolean, text: string) => (
    <span className={ok ? "ok" : undefined}>
      {ok ? "☑" : "☐"} {text}
    </span>
  );

  return (
    <div className="tagged-view">
      <div className="checklist">
        {item(bandsDone, "Judge at least 1 highlight in each score band")}
        {item(belowDone, "Judge at least 1 highlight below the threshold")}
        {item(complete, "Mark complete")}
      </div>
      {spotCheckError && <p className="error">{spotCheckError}</p>}
      {spotCheck === null && !spotCheckError && <p className="muted">Loading spot-check…</p>}
      {spotCheck && (
        <>
          {spotCheck.bands.map((b) => (
            <Band
              key={b.center}
              label={b.center.toFixed(2)}
              rows={b.rows}
              empty="No highlights in this band"
              codeId={codeId}
              onChanged={onRowChanged}
            />
          ))}
          <Band
            label="Below threshold"
            hint="anything that should be tagged?"
            rows={below}
            empty="No highlights below the threshold"
            codeId={codeId}
            onChanged={onRowChanged}
          />
        </>
      )}
      <div className="tagged-all">
        <button className="link" aria-expanded={listOpen} onClick={() => setListOpen((o) => !o)}>
          {listOpen
            ? "Hide the tagged highlights"
            : `See all ${aboveTotal === null ? "" : `${aboveTotal.toLocaleString()} `}tagged highlights`}
        </button>
        {listOpen && <TaggedList codeId={codeId} page={page} onPage={setPage} skip={spotIds} onChanged={onRowChanged} />}
      </div>
    </div>
  );
}
