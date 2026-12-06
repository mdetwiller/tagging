import type { Judged } from "../components/ReviewPane";
import type { Row, SpotCheck } from "./types";

/** The row fields a judgment changes, so rows the backend can't list again (a spot-check is
 * random and leaves out judged highlights) still show the verdict. */
export function patchJudged(rows: Row[], judged: Judged, codeId: number): Row[] {
  const ids = new Set(judged.highlightIds);
  return rows.map((r) => {
    if (!ids.has(r.highlight_id)) return r;
    if (judged.codeId === codeId) {
      return {
        ...r,
        human: judged.applied ? "applied" : "not_applied",
        final: judged.applied,
        starred: judged.starred ?? r.starred,
      };
    }
    return {
      ...r,
      other_codes: r.other_codes.map((c) => (c.code_id === judged.codeId ? { ...c, final: judged.applied } : c)),
    };
  });
}

/** Applies `f` to every row list of a spot-check: each band's rows and the below-threshold rows. */
export function mapSpotRows(spot: SpotCheck, f: (rows: Row[]) => Row[]): SpotCheck {
  return {
    bands: spot.bands.map((b) => ({ ...b, rows: f(b.rows) })),
    below_threshold: f(spot.below_threshold),
  };
}
