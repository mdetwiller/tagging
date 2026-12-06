import { useState } from "react";
import { errorDetail } from "../lib/api";
import type { Row } from "../lib/types";
import { planAction, verdictOf, type VerdictAction } from "../lib/verdict";

interface VerdictControlProps {
  row: Row;
  codeId: number;
  size?: "large" | "small";
  /** The row as the backend now holds it, so callers can patch their lists without a refetch,
   * and the action that changed it. */
  onChanged: (row: Row, action: VerdictAction) => void;
  /** Hands each action to the caller instead of sending it here, so a caller with its own
   * queue (the deck, whose keys act on the same card) runs buttons and keys through one path.
   * `onChanged` is then not called. */
  onAction?: (action: VerdictAction) => void;
}

/** ☆ · Yes · Edge case · No · F for one highlight and code (actions in `lib/verdict.ts`). */
export default function VerdictControl({ row, codeId, size = "large", onChanged, onAction }: VerdictControlProps) {
  const [sending, setSending] = useState(false);
  const busy = sending;
  const [error, setError] = useState<string | null>(null);
  const current = verdictOf(row);

  async function run(action: VerdictAction) {
    if (onAction) {
      onAction(action);
      return;
    }
    const plan = planAction(row, codeId, action);
    if (!plan) return;
    setSending(true);
    setError(null);
    try {
      await plan.send();
      onChanged(plan.next, action);
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setSending(false);
    }
  }

  const on = (active: boolean) => (active ? " on" : "");

  return (
    <span className={`verdict-control vc-${size}`}>
      <button
        type="button"
        className={`vc-btn vc-star${on(row.starred)}`}
        aria-pressed={row.starred}
        aria-label="Best example"
        title="Best example: pins it for Jev and counts as Yes"
        disabled={busy}
        onClick={() => run("star")}
      >
        {row.starred ? "★" : "☆"}
      </button>
      <button type="button" className={`vc-btn vc-yes${on(current === "yes")}`} aria-pressed={current === "yes"} disabled={busy} onClick={() => run("yes")}>
        Yes
      </button>
      <button type="button" className={`vc-btn vc-edge${on(current === "edge")}`} aria-pressed={current === "edge"} disabled={busy} onClick={() => run("edge")}>
        Edge case
      </button>
      <button type="button" className={`vc-btn vc-no${on(current === "no")}`} aria-pressed={current === "no"} disabled={busy} onClick={() => run("no")}>
        No
      </button>
      <button
        type="button"
        className={`vc-btn vc-fac${on(row.facilitator)}`}
        aria-pressed={row.facilitator}
        aria-label="Facilitator turn"
        title="Facilitator turn: left out of every code"
        disabled={busy}
        onClick={() => run("facilitator")}
      >
        F
      </button>
      {error && <span className="error">{error}</span>}
    </span>
  );
}
