import type { CodeStage } from "../lib/stage";

export type { CodeStage };

const STAGE_WORDS: Record<CodeStage, string> = {
  reviewing: "Reviewing",
  ready: "Ready to bulk tag",
  tagged: "Tagged",
  finished: "Finished",
  out_of_date: "Out of date: definition changed after the bulk run",
};

/** A coloured dot for the stage; a finished code shows a green check. Hovering gives the word. */
export function StatusDot({ status }: { status: CodeStage }) {
  if (status === "finished") {
    return (
      <span className="status-check" title={STAGE_WORDS.finished} role="img" aria-label={STAGE_WORDS.finished}>
        ✓
      </span>
    );
  }
  return <span className={`status-dot sd-${status}`} title={STAGE_WORDS[status]} role="img" aria-label={STAGE_WORDS[status]} />;
}

const UNLOCK_STEPS = 5;

/** Five dots toward unlocking bulk tagging: `count` filled grey, or all blue once ready. */
export function UnlockDots({ count, ready }: { count: number; ready: boolean }) {
  const filled = ready ? UNLOCK_STEPS : Math.max(0, Math.min(count, UNLOCK_STEPS));
  const tip = ready ? "Bulk tagging unlocked" : `${filled} of ${UNLOCK_STEPS} toward unlocking bulk tagging`;
  return (
    <span className={`unlock-dots${ready ? " ready" : ""}`} title={tip} role="img" aria-label={tip}>
      {Array.from({ length: UNLOCK_STEPS }, (_, i) => (
        <i key={i} className={i < filled ? "f" : undefined} />
      ))}
    </span>
  );
}

const PILL_TIPS: Record<CodeStage, (n: number) => string> = {
  reviewing: (n) => `${n} of ${UNLOCK_STEPS} toward unlocking bulk tagging`,
  ready: () => "Bulk tagging unlocked",
  tagged: (n) => `${n} highlights tagged`,
  finished: (n) => `${n} highlights tagged`,
  out_of_date: (n) => `${n} highlights tagged before the definition changed`,
};

/** A count of highlights, coloured by stage: green for tagged and finished, yellow out of date. */
export function CountPill({ count, stage }: { count: number; stage: CodeStage }) {
  return (
    <span className={`count-pill cp-${stage}`} title={PILL_TIPS[stage](count)}>
      {count}
    </span>
  );
}
