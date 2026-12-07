import type { AgreementCurrent } from "./types";

/** The hover for agreement on the current version, shared by the header and the code list. */
export function agreementTitle(a: AgreementCurrent): string {
  const base = `${a.n} ${a.n === 1 ? "verdict" : "verdicts"} compared with Jev's calls on the current version`;
  return a.skipped > 0 ? `${base}; ${a.skipped} older ${a.skipped === 1 ? "call" : "calls"} left out` : base;
}
