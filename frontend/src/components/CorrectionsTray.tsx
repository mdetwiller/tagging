import { useEffect, useRef, useState } from "react";
import { api, errorDetail } from "../lib/api";
import type { AllCorrections, Row } from "../lib/types";
import ClampText from "./ClampText";
import VerdictControl from "./VerdictControl";

interface Props {
  /** Thresholds by code id, for the eyebrow's "tagged" / "not tagged". */
  thresholds: Record<number, number>;
  /** Changes whenever corrections may have changed (the bulk overview was refetched). */
  refreshKey: unknown;
  /** A verdict was given here: the overview and the open code page refetch. */
  onJudged: () => void;
}

function youSaid(row: Row): string {
  if (row.human === "not_applied") return "No";
  return row.edge_case ? "Edge case" : "Yes";
}

function jevSaid(row: Row, threshold: number | undefined): string {
  if (row.ai_probability === null) return "Jev has no answer";
  const tagged = threshold !== undefined && row.ai_probability >= threshold;
  return `Jev ${row.ai_probability.toFixed(2)}, ${tagged ? "tagged" : "not tagged"}`;
}

/** "N corrections waiting ▸": opens, in place, only the corrected highlights of finished codes. */
export default function CorrectionsTray({ thresholds, refreshKey, onJudged }: Props) {
  const [data, setData] = useState<AllCorrections | null>(null);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const request = useRef(0);

  useEffect(() => {
    const n = ++request.current;
    api.allCorrections().then(
      (d) => {
        if (n === request.current) {
          setData(d);
          setError(null);
        }
      },
      (err) => {
        if (n === request.current) setError(errorDetail(err));
      }
    );
  }, [refreshKey]);

  function patchRow(codeId: number, next: Row) {
    setData((prev) =>
      prev && {
        codes: prev.codes.map((c) =>
          c.code_id === codeId ? { ...c, rows: c.rows.map((r) => (r.highlight_id === next.highlight_id ? next : r)) } : c
        ),
      }
    );
    onJudged();
  }

  if (error) return <p className="error corrections-tray-error">Corrections: {error}</p>;
  const total = data?.codes.reduce((sum, c) => sum + c.rows.length, 0) ?? 0;
  if (total === 0) return null;

  return (
    <div className="corrections-tray">
      <button className="tray-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        {total} {total === 1 ? "correction" : "corrections"} waiting {open ? "▾" : "▸"}
      </button>
      {open && data && (
        <div className="tray-panel">
          {data.codes.map((c) => (
            <section key={c.code_id} className="tray-code">
              <h4>{c.name}</h4>
              {c.rows.map((row) => (
                <div key={row.highlight_id} className="tray-row">
                  <div className="eyebrow">
                    You said: {youSaid(row)} · {jevSaid(row, thresholds[c.code_id])}
                  </div>
                  <VerdictControl row={row} codeId={c.code_id} size="small" onChanged={(next) => patchRow(c.code_id, next)} />
                  <ClampText key={row.highlight_id} text={row.text} />
                </div>
              ))}
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
