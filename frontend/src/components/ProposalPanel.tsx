import { useEffect, useState } from "react";
import { api, errorDetail, errorStatus } from "../lib/api";
import type { Judged } from "./ReviewPane";
import type {
  Agreement,
  ChangeType,
  CodeValues,
  Proposal,
  ProposalOutlier,
  ProposalOutliers,
  ProposalPart,
  ProposalScoreSummary,
  ProposalStatus,
  ScoreStatus,
} from "../lib/types";

/** The drift check started when a review session ended, kept by App per code. */
export type DriftState =
  | { kind: "drafting" }
  | { kind: "no_change"; reason: string }
  | { kind: "error"; message: string };

interface Props {
  /** Newest first; undefined until loaded. */
  proposals: Proposal[] | undefined;
  drift: DriftState | undefined;
  /** Replaces one proposal in App's map (after a poll or a score start). */
  onUpdated: (proposal: Proposal) => void;
  /** Refreshes this code's proposals. */
  onRefresh: () => Promise<void>;
  /** After accept or rollback: refreshes the codebook, embedding status and proposals. */
  onDecided: () => Promise<void>;
  /** Marks the proposal's disagreements in the review and scrolls to the first one. */
  onShowDisagreements: (highlightIds: number[]) => void;
  /** After a verdict is changed from the outlier lists: the review's usual refresh. */
  onJudged: (judged: Judged) => Promise<void>;
}

const POLL_MS = 2000;

const STATUS_LABELS: Record<ProposalStatus, string> = {
  suggested: "suggested",
  accepted: "accepted",
  dismissed: "dismissed",
  rolled_back: "rolled back",
  no_change: "no change",
  failed: "failed",
};

const CHANGE_LABELS: Record<ChangeType, string> = {
  narrow: "Narrow: fewer highlights count",
  widen: "Widen: more highlights count",
  reframe: "Reframe: redrawn on a different distinction",
  threshold_only: "Threshold only",
  no_change: "No change",
};

function partsOf(p: Proposal): ProposalPart[] {
  const parts: ProposalPart[] = [];
  if (p.proposed.name !== undefined) parts.push("name");
  if (p.proposed.definition !== undefined) parts.push("definition");
  if (p.proposed.threshold !== undefined) parts.push("threshold");
  if (p.proposed.include !== undefined || p.proposed.exclude !== undefined) parts.push("rules");
  return parts;
}

const PART_FIELDS: Record<ProposalPart, (keyof CodeValues)[]> = {
  name: ["name"],
  definition: ["definition"],
  threshold: ["threshold"],
  rules: ["include", "exclude"],
};

function shorten(text: string, max = 60): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

function describeRules(include: string[], exclude: string[]): string {
  const list = (rules: string[], kind: string) =>
    rules.length === 0
      ? `no ${kind} rules`
      : rules.length <= 2
        ? `${kind} "${rules.map((r) => shorten(r, 40)).join('", "')}"`
        : `${rules.length} ${kind} rules`;
  return `${list(include, "include")}, ${list(exclude, "exclude")}`;
}

/** "<part>: <applied> → <base>" for each part the proposal applied, i.e. what a rollback restores. */
function rollbackChanges(p: Proposal): string[] {
  const applied = p.applied ?? {};
  const lines: string[] = [];
  for (const part of Object.keys(PART_FIELDS) as ProposalPart[]) {
    if (!PART_FIELDS[part].every((f) => applied[f] !== undefined)) continue;
    if (part === "rules") {
      lines.push(
        `rules: ${describeRules(applied.include ?? [], applied.exclude ?? [])} → ${describeRules(p.base.include, p.base.exclude)}`
      );
    } else if (part === "threshold") {
      lines.push(`threshold: ${applied.threshold} → ${p.base.threshold}`);
    } else {
      lines.push(`${part}: "${shorten(String(applied[part]))}" → "${shorten(String(p.base[part]))}"`);
    }
  }
  return lines;
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function formatPercent(p: number | null | undefined): string {
  return p === null || p === undefined ? "—" : `${Math.round(p * 100)}%`;
}

function formatKappa(k: number | null | undefined): string {
  return k === null || k === undefined ? "—" : k.toFixed(2);
}

function parseLines(text: string): string[] {
  return text
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l !== "");
}

/** `replacedBy`, when given, is the proposed list: current rules not in it are struck through. */
function RuleList({ rules, replacedBy }: { rules: string[]; replacedBy?: string[] }) {
  if (rules.length === 0) return <p className="muted">(none)</p>;
  return (
    <ul className="rule-list">
      {rules.map((r, i) => (
        <li key={i}>{replacedBy && !replacedBy.includes(r) ? <del title="Removed by this proposal">{r}</del> : r}</li>
      ))}
    </ul>
  );
}

export default function ProposalPanel({
  proposals,
  drift,
  onUpdated,
  onRefresh,
  onDecided,
  onShowDisagreements,
  onJudged,
}: Props) {
  const [notice, setNotice] = useState<string | null>(null);
  const suggested = proposals?.find((p) => p.status === "suggested");
  const history = proposals?.filter((p) => p.status !== "suggested") ?? [];
  const newestAccepted = proposals?.find((p) => p.status === "accepted");

  return (
    <>
      {drift?.kind === "drafting" && <p className="muted">Checking this code for drift…</p>}
      {drift?.kind === "no_change" && (
        <p className="muted">
          The drift check proposed no change to this code{drift.reason ? `: ${drift.reason}` : "."}
        </p>
      )}
      {drift?.kind === "error" && <p className="error">Drift check: {drift.message}</p>}
      {notice && <p className="ok">{notice}</p>}
      {suggested && (
        <SuggestedProposal
          key={suggested.id}
          proposal={suggested}
          onUpdated={onUpdated}
          onRefresh={onRefresh}
          onDecided={onDecided}
          onNotice={setNotice}
          onShowDisagreements={onShowDisagreements}
          onJudged={onJudged}
        />
      )}
      {history.length > 0 && (
        <details className="proposal-history">
          <summary>Proposal history ({history.length})</summary>
          <ul>
            {history.map((p) => (
              <HistoryItem
                key={p.id}
                proposal={p}
                canRollBack={p.id === newestAccepted?.id}
                onDecided={onDecided}
                onNotice={setNotice}
              />
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

interface SuggestedProps {
  proposal: Proposal;
  onUpdated: (proposal: Proposal) => void;
  onRefresh: () => Promise<void>;
  onDecided: () => Promise<void>;
  onNotice: (notice: string | null) => void;
  onShowDisagreements: (highlightIds: number[]) => void;
  onJudged: (judged: Judged) => Promise<void>;
}

function SuggestedProposal({
  proposal,
  onUpdated,
  onRefresh,
  onDecided,
  onNotice,
  onShowDisagreements,
  onJudged,
}: SuggestedProps) {
  const { base, proposed } = proposal;
  const parts = partsOf(proposal);
  const initial = {
    name: proposed.name ?? base.name,
    definition: proposed.definition ?? base.definition,
    threshold: String(proposed.threshold ?? base.threshold),
    include: (proposed.include ?? base.include).join("\n"),
    exclude: (proposed.exclude ?? base.exclude).join("\n"),
  };
  const [ticked, setTicked] = useState<Set<ProposalPart>>(() => new Set(parts));
  const [name, setName] = useState(initial.name);
  const [definition, setDefinition] = useState(initial.definition);
  const [threshold, setThreshold] = useState(initial.threshold);
  const [include, setInclude] = useState(initial.include);
  const [exclude, setExclude] = useState(initial.exclude);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const scoring = proposal.score_status === "running";

  // Polls while a Jev test runs; unmounting (leaving the code) or the test ending stops it.
  useEffect(() => {
    if (!scoring) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = () => {
      timer = setTimeout(() => {
        api.proposal(proposal.id).then(
          (p) => {
            if (cancelled) return;
            setError(null);
            onUpdated(p);
            if (p.score_status === "running") poll();
          },
          (err) => {
            if (cancelled) return;
            setError(errorDetail(err));
            const status = errorStatus(err);
            // A 4xx won't fix itself (the proposal is gone or the request is wrong); stop asking.
            if (status === null || status < 400 || status >= 500) poll();
          }
        );
      }, POLL_MS);
    };
    poll();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [scoring, proposal.id, onUpdated]);

  function toggle(part: ProposalPart) {
    setTicked((prev) => {
      const next = new Set(prev);
      if (next.has(part)) next.delete(part);
      else next.add(part);
      return next;
    });
  }

  async function act(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    onNotice(null);
    try {
      await action();
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  const testWithJev = () =>
    act(async () => {
      await api.scoreProposal(proposal.id);
      onUpdated({ ...proposal, score_status: "running", score_summary: null });
      onUpdated(await api.proposal(proposal.id));
    });

  const dismiss = () =>
    act(async () => {
      await api.dismissProposal(proposal.id);
      onNotice("Proposal dismissed.");
      await onRefresh();
    });

  const accept = () =>
    act(async () => {
      const chosen = parts.filter((p) => ticked.has(p));
      const values: Partial<CodeValues> = {};
      if (ticked.has("name") && name.trim() !== initial.name.trim()) values.name = name;
      if (ticked.has("definition") && definition.trim() !== initial.definition.trim()) values.definition = definition;
      if (ticked.has("threshold") && threshold !== initial.threshold) {
        const t = Number(threshold);
        if (threshold.trim() === "" || Number.isNaN(t) || t < 0 || t > 1) {
          throw new Error("The threshold must be a number from 0 to 1.");
        }
        if (t !== Number(initial.threshold)) values.threshold = t;
      }
      if (ticked.has("rules") && (include !== initial.include || exclude !== initial.exclude)) {
        values.include = parseLines(include);
        values.exclude = parseLines(exclude);
      }
      const accepted = await api.acceptProposal(proposal.id, {
        parts: chosen,
        ...(Object.keys(values).length > 0 ? { values } : {}),
      });
      const written = accepted.applied?.test_calls_written ?? 0;
      const notes = ["Proposal accepted."];
      if (written > 0) notes.push(`Agreement now uses the Jev test's ${written} answers.`);
      else if (proposal.score_status === "done")
        notes.push("Agreement still uses the earlier calls, because what you accepted differs from what was tested.");
      if (chosen.includes("name") || chosen.includes("definition"))
        notes.push("The code's query needs a new embedding before Find more works for it.");
      const resample = accepted.resample;
      if (resample?.started)
        notes.push(`Rerunning the sample's ${resample.highlights} unjudged highlights under the new wording.`);
      else if (resample) notes.push(`The sample was not rerun: ${resample.reason}`);
      onNotice(notes.join(" "));
      await onDecided();
    });

  const n = proposal.disagreements.length;
  const summary = proposal.score_summary;
  const anyTicked = parts.some((p) => ticked.has(p));
  const stale = new Set(proposal.stale_parts ?? []);
  const anyStale = parts.some((p) => stale.has(p));

  return (
    <section className="panel proposal">
      <h3>Drift proposal</h3>
      {proposal.change_type ? (
        <p className="proposal-change-type">{CHANGE_LABELS[proposal.change_type]}</p>
      ) : (
        proposal.rationale && <p className="proposal-rationale">{proposal.rationale}</p>
      )}
      <p className="muted">
        <button className="link" onClick={() => onShowDisagreements(proposal.disagreements)} disabled={n === 0}>
          Based on {n} disagreement{n === 1 ? "" : "s"}
        </button>
        {" · "}drafted {formatDate(proposal.created_at)}
      </p>
      <table className="proposal-parts">
        <thead>
          <tr>
            <th>Accept</th>
            <th>Current</th>
            <th>Proposed</th>
          </tr>
        </thead>
        <tbody>
          {parts.includes("name") && (
            <PartRow part="name" stale={stale} label="Name" ticked={ticked} onToggle={toggle} current={base.name}>
              <input value={name} onChange={(e) => setName(e.target.value)} disabled={!ticked.has("name")} />
            </PartRow>
          )}
          {parts.includes("definition") && (
            <PartRow part="definition" stale={stale} label="Definition" ticked={ticked} onToggle={toggle} current={base.definition}>
              <textarea
                rows={4}
                value={definition}
                onChange={(e) => setDefinition(e.target.value)}
                disabled={!ticked.has("definition")}
              />
            </PartRow>
          )}
          {parts.includes("threshold") && (
            <PartRow part="threshold" stale={stale} label="Threshold" ticked={ticked} onToggle={toggle} current={String(base.threshold)}>
              <input
                type="number"
                min={0}
                max={1}
                step={0.05}
                value={threshold}
                onChange={(e) => setThreshold(e.target.value)}
                disabled={!ticked.has("threshold")}
              />
            </PartRow>
          )}
          {parts.includes("rules") && (
            <PartRow
              part="rules"
              stale={stale}
              label="Rules"
              ticked={ticked}
              onToggle={toggle}
              current={
                <>
                  <strong>Include</strong>
                  <RuleList rules={base.include} replacedBy={proposed.include} />
                  <strong>Exclude</strong>
                  <RuleList rules={base.exclude} replacedBy={proposed.exclude} />
                </>
              }
            >
              <label>
                Include (one rule per line)
                <textarea
                  rows={4}
                  value={include}
                  onChange={(e) => setInclude(e.target.value)}
                  disabled={!ticked.has("rules")}
                />
              </label>
              <label>
                Exclude (one rule per line)
                <textarea
                  rows={4}
                  value={exclude}
                  onChange={(e) => setExclude(e.target.value)}
                  disabled={!ticked.has("rules")}
                />
              </label>
            </PartRow>
          )}
        </tbody>
      </table>
      {anyStale && (
        <p className="warn">Accepting will be refused for changed parts; dismiss and end a new session to redraft.</p>
      )}
      <div className="proposal-actions">
        <button onClick={testWithJev} disabled={busy || scoring}>
          {scoring ? "Testing with Jev…" : "Test with Jev"}
        </button>
        <button onClick={accept} disabled={busy || scoring || !anyTicked}>
          Accept selected
        </button>
        <button onClick={dismiss} disabled={busy || scoring}>
          Dismiss
        </button>
      </div>
      {error && <p className="error">{error}</p>}
      {proposal.score_status !== "none" && <ScoreTable status={proposal.score_status} summary={summary ?? {}} />}
      {proposal.score_status === "done" && <Outliers proposalId={proposal.id} codeId={proposal.code_id} onJudged={onJudged} />}
    </section>
  );
}

interface PartRowProps {
  part: ProposalPart;
  /** Parts changed on the code since the proposal was drafted. */
  stale: Set<ProposalPart>;
  label: string;
  ticked: Set<ProposalPart>;
  onToggle: (part: ProposalPart) => void;
  current: React.ReactNode;
  children: React.ReactNode;
}

function PartRow({ part, stale, label, ticked, onToggle, current, children }: PartRowProps) {
  return (
    <tr>
      <td>
        <label className="part-tick">
          <input type="checkbox" checked={ticked.has(part)} onChange={() => onToggle(part)} /> {label}
        </label>
        {stale.has(part) && <p className="warn">changed since drafted</p>}
      </td>
      <td className="part-current">{current}</td>
      <td className="part-proposed">{children}</td>
    </tr>
  );
}

function ScoreTable({ status, summary }: { status: ScoreStatus; summary: ProposalScoreSummary }) {
  const rows: { label: string; value: (a: Agreement | undefined) => string }[] = [
    { label: "n", value: (a) => (a ? String(a.n) : "—") },
    { label: "Percent match", value: (a) => formatPercent(a?.percent_match) },
    { label: "Kappa", value: (a) => formatKappa(a?.kappa) },
  ];
  return (
    <div className="score">
      {status === "running" && <p className="muted">Testing with Jev… {summary.after?.n ?? 0} highlights scored so far.</p>}
      {status === "done" && <p className="muted">Jev test against the highlights you judged:</p>}
      {(summary.before || summary.after) && (
        <table className="score-table">
          <thead>
            <tr>
              <th />
              <th>Current</th>
              <th>Proposed</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.label}>
                <th>{r.label}</th>
                <td>{r.value(summary.before)}</td>
                <td>{r.value(summary.after)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {(summary.failed_requests ?? 0) > 0 && (
        <p className="warn">{summary.failed_requests} Jev requests failed; those highlights were skipped.</p>
      )}
      {(summary.missing_answers ?? 0) > 0 && <p className="warn">{summary.missing_answers} answers were missing.</p>}
      {status === "failed" && <p className="error">The Jev test failed{summary.error ? `: ${summary.error}` : "."}</p>}
    </div>
  );
}

function formatVerdict(human: ProposalOutlier["human"]): string {
  return human === "applied" ? "you: applies" : "you: does not apply";
}

interface OutlierListProps {
  title: string;
  items: ProposalOutlier[];
  codeId: number;
  onJudged: (judged: Judged) => Promise<void>;
}

/** Each outlier can be rejudged in place, since refining a code can change what the
 * researcher thinks belongs to it. The test's numbers keep the verdicts it was scored on. */
function OutlierList({ title, items, codeId, onJudged }: OutlierListProps) {
  const [changed, setChanged] = useState<Map<number, ProposalOutlier["human"]>>(new Map());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function rejudge(highlightId: number, applied: boolean) {
    setBusy(true);
    setError(null);
    try {
      await api.judge({ code_id: codeId, highlight_ids: [highlightId], applied });
      setChanged((prev) => new Map(prev).set(highlightId, applied ? "applied" : "not_applied"));
      await onJudged({ codeId, highlightIds: [highlightId], applied });
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h4>
        {title} ({items.length})
      </h4>
      {items.length === 0 ? (
        <p className="muted">None.</p>
      ) : (
        <ul className="outlier-list">
          {items.map((o) => {
            const verdict = changed.get(o.highlight_id) ?? o.human;
            return (
              <li key={o.highlight_id}>
                <p className="outlier-text">{o.text}</p>
                <p className="muted">
                  {formatVerdict(verdict)}
                  {verdict !== o.human && ` (changed from ${formatVerdict(o.human).slice(5)})`} · current{" "}
                  {formatPercent(o.current_p)} · proposed {formatPercent(o.proposed_p)}
                </p>
                <div className="outlier-actions">
                  <button
                    aria-pressed={verdict === "applied"}
                    disabled={busy || verdict === "applied"}
                    onClick={() => rejudge(o.highlight_id, true)}
                  >
                    ✓ Applies
                  </button>
                  <button
                    aria-pressed={verdict === "not_applied"}
                    disabled={busy || verdict === "not_applied"}
                    onClick={() => rejudge(o.highlight_id, false)}
                  >
                    ✗ Doesn't apply
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {error && <p className="error">{error}</p>}
    </>
  );
}

/** After a finished Jev test: the highlights the proposal still gets wrong, on request. */
function Outliers({
  proposalId,
  codeId,
  onJudged,
}: {
  proposalId: number;
  codeId: number;
  onJudged: (judged: Judged) => Promise<void>;
}) {
  const [outliers, setOutliers] = useState<ProposalOutliers | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function load() {
    setLoading(true);
    setError(null);
    api
      .proposalOutliers(proposalId)
      .then(setOutliers, (err) => setError(errorDetail(err)))
      .finally(() => setLoading(false));
  }

  if (!outliers) {
    return (
      <div className="outliers">
        <button className="link" onClick={load} disabled={loading}>
          {loading ? "Loading outliers…" : "Show outliers"}
        </button>
        {error && <p className="error">{error}</p>}
      </div>
    );
  }
  return (
    <div className="outliers">
      <p className="muted">
        Changed your mind about one? Rejudge it here. The numbers above stay as tested; run Test with Jev again to
        score the proposal against your new verdicts.
      </p>
      <OutlierList title="Newly wrong" items={outliers.newly_wrong} codeId={codeId} onJudged={onJudged} />
      <OutlierList title="Still wrong" items={outliers.still_wrong} codeId={codeId} onJudged={onJudged} />
      <p className="muted">
        {outliers.fixed} fixed · {outliers.agreeing} agreeing throughout
        {outliers.unscored > 0 ? ` · ${outliers.unscored} without an answer` : ""}
      </p>
      <button className="link" onClick={() => setOutliers(null)}>
        Hide outliers
      </button>
    </div>
  );
}

interface HistoryItemProps {
  proposal: Proposal;
  canRollBack: boolean;
  onDecided: () => Promise<void>;
  onNotice: (notice: string | null) => void;
}

function HistoryItem({ proposal, canRollBack, onDecided, onNotice }: HistoryItemProps) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = proposal.change_type && proposal.change_type !== "no_change" ? CHANGE_LABELS[proposal.change_type] : "";
  const firstLine = label || proposal.rationale.split("\n")[0] || proposal.ai_metadata?.error || "";

  async function rollBack() {
    setBusy(true);
    setError(null);
    onNotice(null);
    try {
      await api.rollbackProposal(proposal.id);
      setConfirming(false);
      const applied = proposal.applied ?? {};
      onNotice(
        applied.name !== undefined || applied.definition !== undefined
          ? "Proposal rolled back. The code's query needs a new embedding before Find more works for it."
          : "Proposal rolled back."
      );
      await onDecided();
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="proposal-history-item">
      <span className={`proposal-status status-${proposal.status}`}>{STATUS_LABELS[proposal.status]}</span>{" "}
      <span className="muted">{formatDate(proposal.created_at)}</span> {firstLine}
      {canRollBack && !confirming && (
        <>
          {" "}
          <button onClick={() => setConfirming(true)} disabled={busy}>
            Roll back
          </button>
        </>
      )}
      {confirming && (
        <div className="confirm">
          Restore the code's values from before this proposal was accepted?
          <ul>
            {rollbackChanges(proposal).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <button onClick={rollBack} disabled={busy}>
            {busy ? "Rolling back…" : "Roll back"}
          </button>{" "}
          <button onClick={() => setConfirming(false)} disabled={busy}>
            Cancel
          </button>
        </div>
      )}
      {error && <p className="error">{error}</p>}
    </li>
  );
}
