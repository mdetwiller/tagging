import { useState, type ReactNode } from "react";
import { errorDetail } from "../lib/api";
import type { BulkState, BulkUnlock, RunStatus } from "../lib/types";

interface Props {
  codeId: number;
  /** GET /codes/{id}/bulk; null until it loads. */
  state: BulkState | null;
  /** The code's bulk run for progress: the polled run while it is this code's bulk run, else `state.run`. */
  run: RunStatus | null;
  /** Any Jev job is running (only one runs at a time). */
  anyRunning: boolean;
  onStart: (codeId: number) => Promise<void>;
  onCancel: (runId: number) => Promise<void>;
  onResume: (runId: number) => Promise<void>;
}

function n(x: number | undefined): string {
  return (x ?? 0).toLocaleString();
}

/** Shows whichever path is closer to unlocking; on a tie, the refinement path. */
function LockedProgress({ unlock }: { unlock: BulkUnlock }) {
  const refinementLeft = unlock.needed - unlock.judged_since_refinement;
  const streakLeft = unlock.streak_needed - unlock.streak;
  if (unlock.refined_at !== null && refinementLeft <= streakLeft) {
    return (
      <p className="muted">
        Bulk tagging: {unlock.judged_since_refinement} of {unlock.needed} judged since your last refinement
      </p>
    );
  }
  return (
    <p className="muted">
      Bulk tagging: {unlock.streak} of {unlock.streak_needed} in a row agree with Jev
    </p>
  );
}

export default function BulkTaggingPanel({ codeId, state, run, anyRunning, onStart, onCancel, onResume }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cancelRequested, setCancelRequested] = useState<number | null>(null);
  // A resume restarts the same run row, so a cancel only stays requested while that run still runs.
  if (cancelRequested !== null && (run?.id !== cancelRequested || run.status !== "running")) {
    setCancelRequested(null);
  }

  if (!state) return null;

  async function act(action: () => Promise<void>) {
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

  function cancel(runId: number) {
    return act(async () => {
      await onCancel(runId);
      setCancelRequested(runId);
    });
  }

  const { unlock } = state;
  const a = unlock.agreement;
  const summary = run?.summary;
  const blockedTitle = anyRunning ? "Another run is running" : undefined;

  const startButton = (
    <div>
      <button onClick={() => act(() => onStart(codeId))} disabled={busy || anyRunning} title={blockedTitle}>
        Tag all highlights
      </button>
      {a.n > 0 && (
        <span className="muted">
          {" "}
          {a.both_yes + a.both_no} of {a.n} match
        </span>
      )}
      {unlock.agreement_warning && (
        <p className="warn">Your verdicts and Jev’s often disagree on this code. Check it before tagging everything.</p>
      )}
    </div>
  );

  const resumeButton = (
    <button
      onClick={() => run && act(() => onResume(run.id))}
      disabled={busy || anyRunning || run === null}
      title={blockedTitle}
    >
      Resume
    </button>
  );

  let body: ReactNode;
  // A run that went stale while running still shows its progress, so it can be cancelled.
  const shownState = run?.status === "running" ? "running" : state.state;
  switch (shownState) {
    case "locked":
      body = <LockedProgress unlock={unlock} />;
      break;
    case "ready":
      body = startButton;
      break;
    case "running": {
      const total = summary?.total ?? 0;
      const answered = summary?.answered ?? 0;
      const requested = run !== null && cancelRequested === run.id;
      body = (
        <div className="bulk-progress">
          <span>Bulk tagging</span>{" "}
          <progress max={total || undefined} value={total ? answered : undefined} />{" "}
          <span className="muted">
            {n(answered)}/{n(total)}
          </span>{" "}
          <button onClick={() => run && cancel(run.id)} disabled={busy || requested || run === null}>
            {requested ? "Cancel requested" : "Cancel"}
          </button>
        </div>
      );
      break;
    }
    case "interrupted":
      body = (
        <div>
          <span>
            Bulk tagging interrupted: {n(summary?.answered)}/{n(summary?.total)} highlights reviewed
          </span>{" "}
          {resumeButton}
        </div>
      );
      break;
    case "done": {
      const unanswered = state.totals?.unanswered ?? 0;
      body = (
        <div>
          <span className="muted">
            Bulk tagging done
            {state.totals && `: ${n(state.totals.above)} above threshold, ${n(state.totals.below)} below`}
            {unanswered > 0 && `, ${n(unanswered)} unanswered`}
          </span>
          {unanswered > 0 && <> {resumeButton}</>}
        </div>
      );
      break;
    }
    case "stale":
      body = (
        <div>
          <p className="warn">
            Bulk results are out of date: the code’s name, definition or rules changed after the run
            {state.totals && ` (${n(state.totals.above)} above threshold, ${n(state.totals.below)} below)`}.
          </p>
          {unlock.unlocked ? startButton : <LockedProgress unlock={unlock} />}
        </div>
      );
      break;
  }

  return (
    <div className="bulk-panel">
      {body}
      {error && <p className="error">{error}</p>}
    </div>
  );
}
