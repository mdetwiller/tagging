import { api } from "./api";
import type { Row } from "./types";

export type Verdict = "yes" | "edge" | "no";
/** What the verdict control's buttons and the deck's keys (Y / E / N / S / F) do. */
export type VerdictAction = Verdict | "star" | "facilitator";

export function verdictOf(row: Row): Verdict | null {
  if (row.human === "not_applied") return "no";
  if (row.human === "applied") return row.edge_case ? "edge" : "yes";
  return null;
}

export interface PlannedAction {
  send: () => Promise<unknown>;
  /** The row as the backend will hold it once `send` succeeds. */
  next: Row;
}

/** The api call and resulting row for an action on one highlight and code, or null when the
 * action changes nothing (giving the verdict it already has). Star and edge case exclude each
 * other, as the backend enforces: starring is a Yes that clears the edge mark, Edge case clears
 * the star, No clears both. */
export function planAction(row: Row, codeId: number, action: VerdictAction): PlannedAction | null {
  const id = row.highlight_id;
  if (action === "star") {
    const starred = !row.starred;
    return {
      send: () => api.star(codeId, id, starred),
      next: starred ? { ...row, starred, human: "applied", final: true, edge_case: false } : { ...row, starred },
    };
  }
  if (action === "facilitator") {
    const marked = !row.facilitator;
    return { send: () => api.setFacilitator([id], marked), next: { ...row, facilitator: marked } };
  }
  if (action === verdictOf(row)) return null;
  const applied = action !== "no";
  const edge = action === "edge";
  return {
    send: () => api.judge({ code_id: codeId, highlight_ids: [id], applied, edge_case: edge }),
    next: {
      ...row,
      human: applied ? "applied" : "not_applied",
      final: applied,
      edge_case: edge,
      starred: action === "yes" ? row.starred : false,
    },
  };
}

/** Whether the action gave the code a verdict: Yes, Edge case, No, or a star (a Yes). */
export function isVerdict(action: VerdictAction, next: Row): boolean {
  return action === "yes" || action === "edge" || action === "no" || (action === "star" && next.starred);
}

/** Another code on a highlight, as a chip names it. */
export interface OtherCode {
  code_id: number;
  name: string;
}

/** A chip's verdict: Yes (from "+ add code") or No (×) for another code on the row's highlight.
 * It never counts in this code's session. */
export function planOtherCode(row: Row, other: OtherCode, applied: boolean): PlannedAction {
  const has = row.other_codes.some((c) => c.code_id === other.code_id);
  const others = has
    ? row.other_codes.map((c) => (c.code_id === other.code_id ? { ...c, final: applied } : c))
    : [...row.other_codes, { code_id: other.code_id, name: other.name, final: applied }];
  return {
    send: () => api.judge({ code_id: other.code_id, highlight_ids: [row.highlight_id], applied }),
    next: { ...row, other_codes: others },
  };
}
