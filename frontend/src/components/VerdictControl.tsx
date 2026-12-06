import { useState } from "react";
import { api, errorDetail } from "../lib/api";
import type { Row } from "../lib/types";

type Verdict = "yes" | "edge" | "no";

interface VerdictControlProps {
  row: Row;
  codeId: number;
  size?: "large" | "small";
  /** The row as the backend now holds it, so callers can patch their lists without a refetch. */
  onChanged: (row: Row) => void;
}

function verdictOf(row: Row): Verdict | null {
  if (row.human === "not_applied") return "no";
  if (row.human === "applied") return row.edge_case ? "edge" : "yes";
  return null;
}

/** ☆ · Yes · Edge case · No · F for one highlight and code. Star and edge case exclude each
 * other, as the backend enforces: starring is a Yes that clears the edge mark, Edge case clears
 * the star, No clears both. */
export default function VerdictControl({ row, codeId, size = "large", onChanged }: VerdictControlProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = verdictOf(row);

  async function send(call: () => Promise<unknown>, next: Row) {
    setBusy(true);
    setError(null);
    try {
      await call();
      onChanged(next);
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  function judge(verdict: Verdict) {
    if (verdict === current) return;
    const applied = verdict !== "no";
    const edge = verdict === "edge";
    send(
      () => api.judge({ code_id: codeId, highlight_ids: [row.highlight_id], applied, edge_case: edge }),
      {
        ...row,
        human: applied ? "applied" : "not_applied",
        final: applied,
        edge_case: edge,
        starred: verdict === "yes" ? row.starred : false,
      }
    );
  }

  function star() {
    const starred = !row.starred;
    send(
      () => api.star(codeId, row.highlight_id, starred),
      starred ? { ...row, starred, human: "applied", final: true, edge_case: false } : { ...row, starred }
    );
  }

  function facilitator() {
    const marked = !row.facilitator;
    send(() => api.setFacilitator([row.highlight_id], marked), { ...row, facilitator: marked });
  }

  const on = (active: boolean) => (active ? " on" : "");

  return (
    <span className={`verdict-control vc-${size}`}>
      <button
        className={`vc-btn vc-star${on(row.starred)}`}
        aria-pressed={row.starred}
        aria-label="Best example"
        title="Best example: pins it for Jev and counts as Yes"
        disabled={busy}
        onClick={star}
      >
        {row.starred ? "★" : "☆"}
      </button>
      <button className={`vc-btn vc-yes${on(current === "yes")}`} aria-pressed={current === "yes"} disabled={busy} onClick={() => judge("yes")}>
        Yes
      </button>
      <button className={`vc-btn vc-edge${on(current === "edge")}`} aria-pressed={current === "edge"} disabled={busy} onClick={() => judge("edge")}>
        Edge case
      </button>
      <button className={`vc-btn vc-no${on(current === "no")}`} aria-pressed={current === "no"} disabled={busy} onClick={() => judge("no")}>
        No
      </button>
      <button
        className={`vc-btn vc-fac${on(row.facilitator)}`}
        aria-pressed={row.facilitator}
        aria-label="Facilitator turn"
        title="Facilitator turn: left out of every code"
        disabled={busy}
        onClick={facilitator}
      >
        F
      </button>
      {error && <span className="error">{error}</span>}
    </span>
  );
}
