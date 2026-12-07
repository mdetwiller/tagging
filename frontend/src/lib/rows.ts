import type { Row, SpotCheck } from "./types";

/** Applies `f` to every row list of a spot-check: each band's rows and the below-threshold rows. */
export function mapSpotRows(spot: SpotCheck, f: (rows: Row[]) => Row[]): SpotCheck {
  return {
    bands: spot.bands.map((b) => ({ ...b, rows: f(b.rows) })),
    below_threshold: f(spot.below_threshold),
  };
}

/** Replaces the row with the same highlight id. */
export function replaceRow(rows: Row[], next: Row): Row[] {
  return rows.map((r) => (r.highlight_id === next.highlight_id ? next : r));
}

/** A correction's "You said: …" verdict. */
export function youSaid(row: Row): string {
  if (row.human === "not_applied") return "No";
  return row.edge_case ? "Edge case" : "Yes";
}

/** A correction's Jev call: "Jev 0.41, not tagged" at the code's threshold. */
export function jevSaid(row: Row, threshold: number | undefined): string {
  if (row.ai_probability === null) return "Jev has no answer";
  const tagged = threshold !== undefined && row.ai_probability >= threshold;
  return `Jev ${row.ai_probability.toFixed(2)}, ${tagged ? "tagged" : "not tagged"}`;
}
