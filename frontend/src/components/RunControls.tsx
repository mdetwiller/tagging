import type { RunStatus } from "../lib/types";

interface Props {
  run: RunStatus | null;
  /** A polling error from the run tracker. */
  pollError: string | null;
  /** Code id -> name, for naming a bulk run's or one-code sample's code. */
  codeNames: Record<number, string>;
}

function describe(run: RunStatus, codeNames: Record<number, string>): string {
  const kind = run.summary?.kind;
  if (kind === "bulk") {
    const id = run.summary?.code_id;
    return `Bulk tagging ${(id !== undefined && codeNames[id]) || `code ${id}`}`;
  }
  if (kind === "sample" && run.summary?.rescore_of != null) return `sample rerun, code ${run.summary.code_id}`;
  if (kind === "sample" && run.summary?.code_id != null) {
    const id = run.summary.code_id;
    return `sample · ${codeNames[id] ?? `code ${id}`}`;
  }
  if (kind === "sample") return "sample";
  if (kind === "find_more" || run.scope_code_id !== null) return `find more, code ${run.scope_code_id}`;
  return "all codes";
}

/** The run status line. Samples start from Getting started or a code's header, not here. */
export default function RunControls({ run, pollError, codeNames }: Props) {
  const codes = run?.summary?.codes ?? {};
  const codeCount = Object.keys(codes).length;
  const positives = Object.values(codes).reduce((sum, c) => sum + c.positives, 0);
  const hardToFind = Object.values(codes).filter((c) => c.few || c.hard_to_find).length;

  return (
    <section className="panel runs">
      <h2>Search runs</h2>
      {pollError && <p className="error">{pollError}</p>}
      {!run && !pollError && <p className="muted">No runs yet.</p>}
      {run && (
        <div className="run-status">
          <p>
            Run {run.id} ({describe(run, codeNames)}): <strong className={`run-${run.status}`}>{run.status}</strong>
          </p>
          <p className="muted">
            {run.requests.toLocaleString()} requests, {run.tokens_used.toLocaleString()} tokens
            {codeCount > 0 && `; ${positives} positives across ${codeCount} codes, ${hardToFind} hard to find`}
            {run.summary?.missing_answers ? `; ${run.summary.missing_answers} missing answers` : ""}
            {run.summary?.failed_requests ? `; ${run.summary.failed_requests} failed requests` : ""}
          </p>
          {run.summary?.error && <p className="error">{run.summary.error}</p>}
        </div>
      )}
    </section>
  );
}
