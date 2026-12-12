import { useEffect, useState, type ReactNode } from "react";
import { api, errorDetail } from "../lib/api";
import { agreementTitle } from "../lib/agreement";
import type { CodeStage } from "../lib/stage";
import type { BulkOverviewEntry, BulkStateName, BulkUnlock, CodeEdit, CodeOut, CodeVersion, RunStatus } from "../lib/types";
import InlineEdit from "./InlineEdit";
import VersionsList from "./VersionsList";

interface Props {
  code: CodeOut;
  stage: CodeStage;
  overview: BulkOverviewEntry;
  unlock: BulkUnlock;
  sessionCount: number;
  onCheckDrift: () => void;
  /** "Rewrite from examples": a proposal written fresh from the judged highlights. */
  onRewrite: () => void;
  /** After a name, definition or threshold edit is saved. */
  onEdited: () => void | Promise<void>;
  /** The proposal panel slot. */
  children?: ReactNode;
  /** The newest run, polled while it runs; only one Jev job runs at a time. */
  run: RunStatus | null;
  /** This code's bulk run: the polled run while it is this code's bulk run, else the current one. */
  bulkRun: RunStatus | null;
  /** From GET /codes/{id}/bulk, which is fresher than the overview right after a start. */
  bulkState: BulkStateName;
  /** The current bulk run's unanswered highlights at the threshold. */
  bulkUnanswered: number;
  /** Find more, a sample rerun (`rescoreSample`) or a fresh one-code sample (`sample`); throws the api error. */
  onStartRun: (codeId: number, rescoreSample?: boolean, sample?: boolean) => Promise<void>;
  onStartBulk: (codeId: number) => Promise<void>;
  onResumeBulk: (runId: number) => Promise<void>;
  /** After a bulk run starts, resumes or is cancelled. */
  onBulkChanged: () => void | Promise<void>;
  /** Tagged: "Mark complete", the filled button. */
  onMarkComplete?: () => Promise<void>;
  /** Holds "Mark complete" back (or explains it) while the spot-check it records is not loaded. */
  markCompleteHint?: { disabled: boolean; title: string } | null;
  /** Finished: a quiet "Reopen" in its place. */
  onReopen?: () => Promise<void>;
  onToggleCorrections?: () => void;
  correctionsOpen?: boolean;
  /** The corrections panel, shown under the flag's line while `correctionsOpen`. */
  corrections?: ReactNode;
}

const UNLOCK_STEPS = 5;
const RING_C = 2 * Math.PI * 15;

function yesNo(yes: boolean): string {
  return yes ? "Yes" : "No";
}

function unlockTip(unlock: BulkUnlock, threshold: number): string {
  const head = unlock.unlocked ? "Bulk tagging is unlocked. It unlocks with either:" : "Bulk tagging unlocks with either:";
  const streakLine = `• ${unlock.streak_needed} in a row agreeing with Jev: ${unlock.streak} so far`;
  // Verdicts since a version count only once the definition has been changed (a refinement).
  const lines =
    unlock.refined_at === null
      ? [
          head,
          streakLine,
          `• ${unlock.needed} verdicts after a change to the definition (none yet)`,
          "Counting: in a row, until the definition is changed.",
        ]
      : [
          head,
          `• ${unlock.needed} verdicts since the last version: ${unlock.judged_since_refinement} so far`,
          streakLine,
          unlock.streak > unlock.judged_since_refinement
            ? "Counting: the in-a-row path, which is further along."
            : "Counting: verdicts since the last version.",
        ];
  const b = unlock.streak_breaker;
  if (b) {
    lines.push(
      "",
      `The in-a-row count restarted at #${b.highlight_id}: you said ${yesNo(b.human)}, Jev said ${yesNo(b.ai_probability >= threshold)}.`
    );
  }
  return lines.join("\n");
}

function UnlockRing({ unlock, threshold }: { unlock: BulkUnlock; threshold: number }) {
  const count = unlock.unlocked
    ? UNLOCK_STEPS
    : Math.min(Math.max(unlock.judged_since_refinement, unlock.streak), UNLOCK_STEPS);
  const tip = unlockTip(unlock, threshold);
  return (
    <span className="ch-item ch-ring" title={tip} aria-label={tip} role="img">
      <svg width="16" height="16" viewBox="0 0 36 36" aria-hidden="true">
        <circle cx="18" cy="18" r="15" fill="none" stroke="#e4e4e0" strokeWidth="5" />
        <circle
          cx="18"
          cy="18"
          r="15"
          fill="none"
          stroke="#3d7fd6"
          strokeWidth="5"
          strokeDasharray={`${(RING_C * count) / UNLOCK_STEPS} ${RING_C}`}
          transform="rotate(-90 18 18)"
        />
      </svg>
      <span className="muted">
        {count} / {UNLOCK_STEPS}
      </span>
    </span>
  );
}

function validateThreshold(v: string): string | null {
  const t = Number(v);
  return v.trim() === "" || Number.isNaN(t) || t < 0 || t > 1 ? "Threshold must be a number from 0 to 1." : null;
}

/** The current include and exclude rules: each list's newest change in the versions. */
function currentRules(versions: CodeVersion[]): { include: string[]; exclude: string[] } {
  const out = { include: [] as string[], exclude: [] as string[] };
  for (const v of versions) {
    for (const c of v.changes) {
      if (c.field === "include" || c.field === "exclude") {
        out[c.field] = (c.after ?? "").split("\n").filter((line) => line.trim() !== "");
      }
    }
  }
  return out;
}

export default function CodeHeader({
  code,
  stage,
  overview,
  unlock,
  sessionCount,
  onCheckDrift,
  onRewrite,
  onEdited,
  children,
  run,
  bulkRun,
  bulkState,
  bulkUnanswered,
  onStartRun,
  onStartBulk,
  onResumeBulk,
  onBulkChanged,
  onMarkComplete,
  markCompleteHint,
  onReopen,
  onToggleCorrections,
  correctionsOpen,
  corrections,
}: Props) {
  const [versions, setVersions] = useState<CodeVersion[] | null>(null);
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cancelRequested, setCancelRequested] = useState<number | null>(null);
  // A resume restarts the same run row, so a cancel only stays requested while that run still runs.
  if (cancelRequested !== null && (bulkRun?.id !== cancelRequested || bulkRun.status !== "running")) {
    setCancelRequested(null);
  }

  // A new code object comes with every codebook refresh, after edits and accepted proposals.
  useEffect(() => {
    let cancelled = false;
    api.codeVersions(code.id).then(
      (v) => {
        if (!cancelled) setVersions(v);
      },
      (err) => {
        if (!cancelled) setError(errorDetail(err));
      }
    );
    return () => {
      cancelled = true;
    };
  }, [code]);

  async function act(action: () => Promise<unknown>) {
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

  async function save(changes: CodeEdit) {
    await api.editCode(code.id, changes);
    await onEdited();
  }

  const anyRunning = run?.status === "running";
  const running = bulkState === "running" || bulkRun?.status === "running";
  const canResume =
    !running && bulkRun !== null && (bulkState === "interrupted" || (bulkState === "done" && bulkUnanswered > 0));
  const reviewing = stage === "reviewing" || stage === "ready" || stage === "out_of_date";
  const blockedTitle = anyRunning ? "Another run is running" : undefined;
  // Matches the backend's find-more refusal: a done current bulk run with no unanswered highlights.
  const bulkDone = bulkState === "done" && bulkUnanswered === 0;

  const forCode = run?.summary?.code_id === code.id;
  const findingMore = anyRunning && run?.scope_code_id === code.id;
  const rescoring = anyRunning && forCode && run?.summary?.rescore_of != null;
  const sampling = anyRunning && forCode && run?.summary?.kind === "sample" && run.summary.rescore_of == null;

  const agreement = overview.agreement_current;
  const pct = agreement.n > 0 ? agreement.percent_match : null;
  const fmt = (x: number) => x.toLocaleString();

  const startBulk = () =>
    act(async () => {
      try {
        await onStartBulk(code.id);
      } finally {
        await onBulkChanged();
      }
    });
  const resume = () =>
    act(async () => {
      try {
        if (bulkRun) await onResumeBulk(bulkRun.id);
      } finally {
        await onBulkChanged();
      }
    });
  const cancel = () =>
    act(async () => {
      if (!bulkRun) return;
      await api.cancelRun(bulkRun.id);
      setCancelRequested(bulkRun.id);
      await onBulkChanged();
    });

  const driftButton = (filled: boolean) => (
    <button
      className={filled ? "btn-primary" : "btn-quiet"}
      onClick={onCheckDrift}
      disabled={reviewing && sessionCount === 0}
      title={reviewing && sessionCount === 0 ? "Judge some highlights first" : undefined}
    >
      Check for drift
    </button>
  );
  const rewriteButton = (
    <button
      className="btn-quiet"
      onClick={onRewrite}
      title="Drafts a new name, definition and rules from every highlight you've judged, ignoring the current ones. You review it like any proposal."
    >
      Rewrite from examples
    </button>
  );
  const tagAllButton = (
    <button
      className="btn-primary"
      onClick={startBulk}
      disabled={busy || anyRunning}
      title={blockedTitle}
    >
      Tag all highlights
    </button>
  );
  const resumeButton = (filled: boolean) => (
    <button className={filled ? "btn-primary" : "btn-quiet"} onClick={resume} disabled={busy || anyRunning} title={blockedTitle}>
      Resume
    </button>
  );

  let actions: ReactNode;
  if (reviewing) {
    const primary =
      bulkState === "interrupted" && canResume
        ? resumeButton(true)
        : unlock.unlocked && (stage === "ready" || stage === "out_of_date")
          ? tagAllButton
          : null;
    actions = (
      <div className="ch-actions">
        <div className="ch-buttons">
          {primary}
          {driftButton(primary === null)}
          {rewriteButton}
        </div>
        <div className="muted ch-session">{sessionCount} judged this session</div>
        {primary === tagAllButton && unlock.agreement.n > 0 && (
          <div className="muted ch-session">
            {unlock.agreement.both_yes + unlock.agreement.both_no} of {unlock.agreement.n} match
          </div>
        )}
        {primary === tagAllButton && unlock.agreement_warning && (
          <p className="warn ch-agreement-warning">
            Your verdicts and Jev’s often disagree on this code. Check it before tagging everything.
          </p>
        )}
      </div>
    );
  } else {
    actions = (
      <div className="ch-actions">
        <div className="ch-buttons">
          {driftButton(false)}
          {rewriteButton}
          {stage === "tagged" && bulkState === "done" && onMarkComplete && (
            <button
              className="btn-primary"
              onClick={() => act(onMarkComplete)}
              disabled={busy || (markCompleteHint?.disabled ?? false)}
              title={markCompleteHint?.title}
            >
              Mark complete
            </button>
          )}
          {stage === "finished" && onReopen && (
            <button className="btn-quiet" onClick={() => act(onReopen)} disabled={busy}>
              Reopen
            </button>
          )}
        </div>
      </div>
    );
  }

  const total = bulkRun?.summary?.total ?? 0;
  const answered = bulkRun?.summary?.answered ?? 0;
  const rules = versions ? currentRules(versions) : { include: [], exclude: [] };

  return (
    <header className="code-header">
      <div className="ch-top">
        <div className="ch-main">
          <InlineEdit
            className="ch-name"
            label="code name"
            value={code.name}
            validate={(v) => (v.trim() === "" ? "The name can't be empty." : null)}
            onSave={(v) => save({ name: v.trim() })}
          />
          <div className="ch-sub">
            <span className="ch-item" title={agreementTitle(agreement)}>
              {pct === null ? (
                "No verdicts to compare with Jev yet"
              ) : (
                <>
                  <b>{Math.round(pct * 100)}%</b> agreement with Jev
                </>
              )}
            </span>
            {reviewing && <UnlockRing unlock={unlock} threshold={code.threshold} />}
            {!reviewing && (
              <span className="ch-item">
                <b>{fmt(overview.tags)}</b> / {fmt(overview.corpus_total)} highlights tagged
              </span>
            )}
            <span className="ch-item muted">
              threshold{" "}
              <InlineEdit
                className="ch-threshold"
                label="threshold"
                value={String(code.threshold)}
                validate={validateThreshold}
                onSave={(v) => save({ threshold: Number(v) })}
              />
            </span>
          </div>
        </div>
        {actions}
      </div>
      {stage === "out_of_date" && (
        <p className="ch-outdated">Bulk tags are out of date ({fmt(overview.tags)} tagged before the change)</p>
      )}
      <InlineEdit
        className="ch-def"
        label="definition"
        multiline
        value={code.definition}
        onSave={(v) => save({ definition: v })}
      />
      {(rules.include.length > 0 || rules.exclude.length > 0) && (
        <div className="ch-rules" title="Rules change only through an accepted proposal">
          {rules.include.length > 0 && (
            <div>
              <span className="ch-rules-label">Include</span>
              <ul>
                {rules.include.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            </div>
          )}
          {rules.exclude.length > 0 && (
            <div>
              <span className="ch-rules-label">Exclude</span>
              <ul>
                {rules.exclude.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
      <div className="ch-links">
        {!reviewing && onToggleCorrections && overview.corrections > 0 && (
          <button className="ch-item ch-flag" aria-expanded={correctionsOpen ?? false} onClick={onToggleCorrections}>
            ⚑ {overview.corrections} {overview.corrections === 1 ? "correction" : "corrections"}{" "}
            {correctionsOpen ? "▴" : "▾"}
          </button>
        )}
        <button
          className="ch-item link"
          aria-expanded={versionsOpen}
          disabled={versions === null || versions.length === 0}
          onClick={() => setVersionsOpen((o) => !o)}
        >
          version {versions?.length ?? "…"}
        </button>
      </div>
      {correctionsOpen && corrections}
      {versionsOpen && versions && <VersionsList versions={versions} />}
      <div className="ch-quiet">
        {reviewing && !running && (
          <>
            <button
              className="btn-quiet"
              onClick={() => act(() => onStartRun(code.id))}
              disabled={busy || anyRunning || bulkDone}
              title={bulkDone ? "every highlight already has a Jev call" : blockedTitle}
            >
              Find more for this code
            </button>
            {overview.has_sample ? (
              <button
                className="btn-quiet"
                onClick={() => act(() => onStartRun(code.id, true))}
                disabled={busy || anyRunning}
                title={
                  blockedTitle ??
                  "Ask Jev about this code again on the shared sample and every highlight you've judged for it, under the current definition. Your verdicts stay."
                }
              >
                Rerun sample
              </button>
            ) : (
              <button
                className="btn-quiet"
                onClick={() => act(() => onStartRun(code.id, false, true))}
                disabled={busy || anyRunning}
                title={blockedTitle ?? "Ask Jev about this code on the shared sample: the same highlights every code is sampled on."}
              >
                Run sample
              </button>
            )}
          </>
        )}
        {!reviewing && canResume && resumeButton(false)}
        {running && (
          <span className="ch-progress">
            <span>Bulk tagging</span>
            <progress max={total || undefined} value={total ? answered : undefined} />
            <span className="muted">
              {fmt(answered)}/{fmt(total)}
            </span>
            <button
              className="btn-quiet"
              onClick={cancel}
              disabled={busy || bulkRun === null || cancelRequested === bulkRun.id}
            >
              {bulkRun !== null && cancelRequested === bulkRun.id ? "Cancel requested" : "Cancel"}
            </button>
          </span>
        )}
        {findingMore && run && (
          <span className="muted">
            Finding more… {run.requests} requests
            {run.summary?.codes?.[String(code.id)] && `, ${run.summary.codes[String(code.id)].positives} positives`}
          </span>
        )}
        {rescoring && run && <span className="muted">Rerunning sample… {run.requests} requests</span>}
        {sampling && run && <span className="muted">Running sample… {run.requests} requests</span>}
      </div>
      {error && <p className="error">{error}</p>}
      {children}
    </header>
  );
}
