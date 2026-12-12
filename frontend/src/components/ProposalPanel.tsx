import { useEffect, useState, type KeyboardEvent, type ReactNode } from "react";
import { api, errorDetail, errorStatus } from "../lib/api";
import type { CodeStage } from "../lib/stage";
import type { VerdictAction } from "../lib/verdict";
import { wordDiff } from "../lib/wordDiff";
import type {
  Agreement,
  ChangeType,
  CodeOut,
  CodeValues,
  Proposal,
  ProposalOutlier,
  ProposalOutliers,
  ProposalPart,
  ProposalScoreSummary,
  ProposalStatus,
  Row,
  ScoreStatus,
} from "../lib/types";
import CallSourceTag from "./CallSource";
import ClampText from "./ClampText";
import OtherCodes from "./OtherCodes";
import VerdictControl from "./VerdictControl";
import HoverTip from "./HoverTip";

/** The drift check started by "Check for drift", kept by App per code. */
export type DriftState =
  | { kind: "drafting"; rewrite: boolean }
  | { kind: "no_change"; reason: string }
  | { kind: "no_disagreement" }
  | { kind: "error"; message: string };

interface Props {
  /** Newest first; undefined until loaded. */
  proposals: Proposal[] | undefined;
  drift: DriftState | undefined;
  /** The code's stage: on a Tagged or Finished code, accepting a new definition makes it Out of date. */
  stage: CodeStage;
  /** Replaces one proposal in App's map (after a poll or a score start). */
  onUpdated: (proposal: Proposal) => void;
  /** Refreshes this code's proposals. */
  onRefresh: () => Promise<void>;
  /** After accept or rollback: refreshes the codebook, embedding status and proposals. */
  onDecided: () => Promise<void>;
  /** A change in the panel (a disagreement or an outlier), as the backend now holds it; `action`
   * is null for a chip (a verdict on another code). */
  onRowChanged: RowChanged;
  /** The codebook's active codes, for the other-code chips. */
  activeCodes: CodeOut[];
}

type RowChanged = (row: Row, action: VerdictAction | null) => void;

const POLL_MS = 2000;

const KAPPA_TIP =
  "agreement after removing what would match by chance; 0 = chance, 1 = perfect; above 0.6 is usually good";

const OUT_OF_DATE_WARNING =
  "Accepting a new definition marks this code Out of date: you'll bulk tag it again. A threshold-only change does not.";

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
  rewrite: "Rewrite: written fresh from your verdicts, not from the current definition",
};

const CHANGE_TITLES: Record<ChangeType, string> = {
  narrow: "Narrow",
  widen: "Widen",
  reframe: "Reframe",
  threshold_only: "Threshold only",
  no_change: "No change",
  rewrite: "Rewrite",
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

/** "drafted just now", "drafted 5 minutes ago", "drafted 3 hours ago", else the date. */
function draftedAgo(iso: string): string {
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (Number.isNaN(seconds)) return "drafted";
  if (seconds < 60) return "drafted just now";
  const plural = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"}`;
  if (seconds < 3600) return `drafted ${plural(Math.floor(seconds / 60), "minute")} ago`;
  if (seconds < 86400) return `drafted ${plural(Math.floor(seconds / 3600), "hour")} ago`;
  return `drafted ${formatDate(iso)}`;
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

function youSaid(row: Row): string {
  if (row.human === "not_applied") return "No";
  if (row.human === "applied") return row.edge_case ? "Edge case" : "Yes";
  return "no verdict";
}

function jevScore(p: number | null): string {
  return p === null ? "Jev has no answer" : `Jev ${p.toFixed(2)}`;
}

/** A row for an outlier that isn't among the disagreement rows: the verdict it was tested on. */
function outlierRow(o: ProposalOutlier): Row {
  return {
    highlight_id: o.highlight_id,
    conversation_id: null,
    project_id: null,
    conversation_title: null,
    speaker: null,
    text: o.text,
    ai_probability: o.current_p,
    human: o.human,
    final: o.human === "applied",
    status: "completed",
    source: null,
    call_source: null,
    starred: false,
    facilitator: false,
    edge_case: false,
    other_codes: o.other_codes,
  };
}

/** `replacedBy`, when given, is the proposed list: current rules not in it are struck through. */
function RuleList({ rules, replacedBy }: { rules: string[]; replacedBy?: string[] }) {
  if (rules.length === 0) return <p className="muted">—</p>;
  return (
    <ul className="rule-list">
      {rules.map((r, i) => (
        <li key={i}>{replacedBy && !replacedBy.includes(r) ? <del title="Removed by this proposal">{r}</del> : r}</li>
      ))}
    </ul>
  );
}

export default function ProposalPanel({ proposals, drift, stage, onUpdated, onRefresh, onDecided, onRowChanged, activeCodes }: Props) {
  const [notice, setNotice] = useState<string | null>(null);
  // The proposal hidden with "Close"; a new proposal opens again.
  const [closedId, setClosedId] = useState<number | null>(null);
  const suggested = proposals?.find((p) => p.status === "suggested");
  const history = proposals?.filter((p) => p.status !== "suggested") ?? [];
  const newestAccepted = proposals?.find((p) => p.status === "accepted");
  const closed = suggested !== undefined && closedId === suggested.id;

  return (
    <div className="proposal-slot">
      {drift?.kind === "drafting" && (
        <p className="muted">{drift.rewrite ? "Rewriting this code from your judged highlights…" : "Checking this code for drift…"}</p>
      )}
      {drift?.kind === "no_change" && (
        <p className="muted">
          The drift check proposed no change to this code{drift.reason ? `: ${drift.reason}` : "."}
        </p>
      )}
      {drift?.kind === "no_disagreement" && (
        <p className="muted">Your verdicts and Jev's agree on this code, so nothing was drafted.</p>
      )}
      {drift?.kind === "error" && <p className="error">Drift check: {drift.message}</p>}
      {notice && <p className="ok">{notice}</p>}
      {suggested && closed && (
        <button className="link proposal-reopen" onClick={() => setClosedId(null)}>
          Proposal{suggested.change_type ? ` (${CHANGE_TITLES[suggested.change_type]})` : ""} ▸
        </button>
      )}
      {suggested && (
        // Hidden rather than unmounted, so edits and a running test's polling survive Close.
        <div hidden={closed}>
          <SuggestedProposal
            key={suggested.id}
            proposal={suggested}
            stage={stage}
            onUpdated={onUpdated}
            onRefresh={onRefresh}
            onDecided={onDecided}
            onNotice={setNotice}
            onClose={() => setClosedId(suggested.id)}
            onRowChanged={onRowChanged}
            activeCodes={activeCodes}
          />
        </div>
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
    </div>
  );
}

interface SuggestedProps {
  proposal: Proposal;
  stage: CodeStage;
  onUpdated: (proposal: Proposal) => void;
  onRefresh: () => Promise<void>;
  onDecided: () => Promise<void>;
  onNotice: (notice: string | null) => void;
  onClose: () => void;
  onRowChanged: RowChanged;
  activeCodes: CodeOut[];
}

function SuggestedProposal({
  proposal,
  stage,
  onUpdated,
  onRefresh,
  onDecided,
  onNotice,
  onClose,
  onRowChanged,
  activeCodes,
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
  const [disOpen, setDisOpen] = useState(false);
  // The disagreement rows in the proposal's order, and every row given a verdict here (outliers
  // too), newest version, so a verdict shows in both lists.
  const [disIds, setDisIds] = useState<number[] | null>(null);
  const [rows, setRows] = useState<Map<number, Row>>(new Map());
  const [disError, setDisError] = useState<string | null>(null);

  const scoring = proposal.score_status === "running";

  useEffect(() => {
    let cancelled = false;
    api.proposalDisagreements(proposal.id).then(
      (d) => {
        if (cancelled) return;
        setDisIds(d.rows.map((r) => r.highlight_id));
        setRows((prev) => {
          const next = new Map(d.rows.map((r) => [r.highlight_id, r] as const));
          for (const [id, r] of prev) next.set(id, r);
          return next;
        });
      },
      (err) => {
        if (!cancelled) setDisError(errorDetail(err));
      }
    );
    return () => {
      cancelled = true;
    };
  }, [proposal.id]);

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

  function rowChanged(row: Row, action: VerdictAction | null) {
    setRows((prev) => new Map(prev).set(row.highlight_id, row));
    onRowChanged(row, action);
  }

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
      const resample = accepted.resample;
      if (resample?.started)
        notes.push(`Rerunning ${resample.highlights} highlights (the sample and the ones you've judged) under the new wording.`);
      else if (resample) notes.push(`The sample was not rerun: ${resample.reason}`);
      onNotice(notes.join(" "));
      await onDecided();
    });

  const disRows = disIds?.map((id) => rows.get(id)).filter((r): r is Row => r !== undefined) ?? null;
  const n = disRows?.length ?? proposal.disagreements.length;
  const edgeCases = disRows?.filter((r) => r.edge_case).length ?? 0;
  const summary = proposal.score_summary;
  const anyTicked = parts.some((p) => ticked.has(p));
  const stale = new Set(proposal.stale_parts ?? []);
  const anyStale = parts.some((p) => stale.has(p));
  const tested = proposal.score_status !== "none";
  const title = proposal.change_type ? CHANGE_TITLES[proposal.change_type] : null;

  return (
    <section className="proposal">
      <div className="pp-head">
        <div>
          <b title={proposal.change_type ? CHANGE_LABELS[proposal.change_type] : undefined}>
            Drift proposal{title ? `: ${title}` : ""}
          </b>{" "}
          <span className="muted" title={formatDate(proposal.created_at)}>
            · {draftedAgo(proposal.created_at)}
          </span>
        </div>
        <button className="link pp-close" onClick={onClose}>
          Close
        </button>
      </div>
      {!proposal.change_type && proposal.rationale && <p className="proposal-rationale">{proposal.rationale}</p>}
      <button className="link pp-dis-toggle" aria-expanded={disOpen} onClick={() => setDisOpen((o) => !o)} disabled={n === 0}>
        {proposal.ai_metadata?.mode === "rewrite" && `Written from ${proposal.ai_metadata.example_count ?? 0} judged highlights · `}
        {proposal.ai_metadata?.mode === "rewrite" ? `${n} disagreement${n === 1 ? "" : "s"}` : `Based on ${n} disagreement${n === 1 ? "" : "s"}`}{" "}
        {disOpen ? "▴" : "▾"}
      </button>
      {disOpen && (
        <div className="pp-dis">
          {disError && <p className="error">{disError}</p>}
          {disRows === null && !disError && <p className="muted">Loading…</p>}
          {disRows && (
            <ul className="pp-rows">
              {disRows.map((row) => (
                <li key={row.highlight_id} className="pp-row">
                  <div className="eyebrow">
                    You said: {youSaid(row)} · {jevScore(row.ai_probability)} <CallSourceTag row={row} />
                  </div>
                  <div className="row-controls">
                    <VerdictControl row={row} codeId={proposal.code_id} size="small" onChanged={rowChanged} />
                    <OtherCodes
                      row={row}
                      codeId={proposal.code_id}
                      activeCodes={activeCodes}
                      onChanged={(r) => rowChanged(r, null)}
                    />
                  </div>
                  <ClampText key={row.highlight_id} text={row.text} />
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <table className="proposal-parts">
        <thead>
          <tr>
            <th className="pp-tick-col">Accept</th>
            <th className="pp-part-col">Part</th>
            <th>Current</th>
            <th>Proposed (click to edit)</th>
          </tr>
        </thead>
        <tbody>
          {parts.includes("name") && (
            <PartRow part="name" stale={stale} label="Name" ticked={ticked} onToggle={toggle} current={base.name}>
              <EditableProposed
                label="proposed name"
                value={name}
                onChange={setName}
                disabled={!ticked.has("name")}
                display={<AddedWords before={base.name} after={name} />}
              />
            </PartRow>
          )}
          {parts.includes("definition") && (
            <PartRow part="definition" stale={stale} label="Definition" ticked={ticked} onToggle={toggle} current={base.definition}>
              <EditableProposed
                label="proposed definition"
                multiline
                value={definition}
                onChange={setDefinition}
                disabled={!ticked.has("definition")}
                display={<AddedWords before={base.definition} after={definition} />}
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
                aria-label="proposed threshold"
              />
            </PartRow>
          )}
          {parts.includes("rules") && (
            <PartRow
              part="rules"
              stale={stale}
              label={
                <>
                  {proposed.include !== undefined && (
                    <div>
                      Include rule
                      {edgeCases > 0 && (
                        <>
                          {" "}
                          <span className="muted">
                            (from {edgeCases} edge case{edgeCases === 1 ? "" : "s"})
                          </span>
                        </>
                      )}
                    </div>
                  )}
                  {proposed.exclude !== undefined && <div>Exclude rule</div>}
                </>
              }
              ticked={ticked}
              onToggle={toggle}
              current={
                <>
                  {proposed.include !== undefined && <RuleList rules={base.include} replacedBy={proposed.include} />}
                  {proposed.exclude !== undefined && <RuleList rules={base.exclude} replacedBy={proposed.exclude} />}
                </>
              }
            >
              {proposed.include !== undefined && (
                <EditableProposed
                  label="proposed include rules, one per line"
                  multiline
                  value={include}
                  onChange={setInclude}
                  disabled={!ticked.has("rules")}
                  display={<AddedRules before={base.include} after={include} />}
                />
              )}
              {proposed.exclude !== undefined && (
                <EditableProposed
                  label="proposed exclude rules, one per line"
                  multiline
                  value={exclude}
                  onChange={setExclude}
                  disabled={!ticked.has("rules")}
                  display={<AddedRules before={base.exclude} after={exclude} />}
                />
              )}
            </PartRow>
          )}
        </tbody>
      </table>
      {anyStale && (
        <p className="warn">Accepting will be refused for changed parts; dismiss and Check for drift again to redraft.</p>
      )}
      {(stage === "tagged" || stage === "finished") && <p className="pp-warnline">{OUT_OF_DATE_WARNING}</p>}
      <div className="proposal-actions">
        <button className="btn-primary" onClick={testWithJev} disabled={busy || scoring}>
          {scoring ? "Testing with Jev…" : tested ? "Test again" : "Test with Jev"}
        </button>
        <button className="btn-quiet" onClick={accept} disabled={busy || scoring || !anyTicked}>
          Accept selected
        </button>
        <button className="btn-quiet" onClick={dismiss} disabled={busy || scoring}>
          Dismiss
        </button>
      </div>
      {error && <p className="error">{error}</p>}
      {tested && <ScoreResults status={proposal.score_status} summary={summary ?? {}} />}
      {proposal.score_status === "done" && (
        <Outliers
          proposalId={proposal.id}
          codeId={proposal.code_id}
          rows={rows}
          activeCodes={activeCodes}
          onChanged={rowChanged}
        />
      )}
    </section>
  );
}

/** The proposed text with the words it adds to `before` highlighted; removed words are left
 * out (the current side still shows them). */
function AddedWords({ before, after }: { before: string; after: string }) {
  if (after.trim() === "") return <span className="muted">—</span>;
  return (
    <>
      {wordDiff(before, after)
        .filter((p) => p.kind !== "removed")
        .map((p, i) => (p.kind === "added" ? <ins key={i}>{p.text}</ins> : <span key={i}>{p.text}</span>))}
    </>
  );
}

/** The proposed rules, one per line, each new one highlighted. */
function AddedRules({ before, after }: { before: string[]; after: string }) {
  const rules = parseLines(after);
  if (rules.length === 0) return <span className="muted">—</span>;
  return (
    <ul className="rule-list">
      {rules.map((r, i) => (
        <li key={i}>{before.includes(r) ? r : <ins>{r}</ins>}</li>
      ))}
    </ul>
  );
}

interface EditableProposedProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
  multiline?: boolean;
  /** What shows while not editing: the value with its additions highlighted. */
  display: ReactNode;
}

/** The proposed side of a part: highlighted until clicked, then a field; blur or Escape shows
 * the highlights again, and the edit is kept for Accept selected. */
function EditableProposed({ label, value, onChange, disabled, multiline = false, display }: EditableProposedProps) {
  const [editing, setEditing] = useState(false);
  if (editing && !disabled) {
    const close = (e: KeyboardEvent) => {
      if (e.key === "Escape" || (!multiline && e.key === "Enter")) setEditing(false);
    };
    return multiline ? (
      <textarea
        className="pp-new-field"
        aria-label={label}
        rows={Math.max(3, value.split("\n").length + 1)}
        value={value}
        autoFocus
        onChange={(e) => onChange(e.target.value)}
        onBlur={() => setEditing(false)}
        onKeyDown={close}
      />
    ) : (
      <input
        className="pp-new-field"
        aria-label={label}
        value={value}
        autoFocus
        onChange={(e) => onChange(e.target.value)}
        onBlur={() => setEditing(false)}
        onKeyDown={close}
      />
    );
  }
  return (
    <div
      className={`pp-new${disabled ? " disabled" : ""}`}
      role="button"
      tabIndex={disabled ? -1 : 0}
      aria-label={`Edit ${label}`}
      aria-disabled={disabled}
      title={disabled ? "Tick Accept to edit" : "Click to edit"}
      onClick={() => !disabled && setEditing(true)}
      onKeyDown={(e) => {
        if (!disabled && (e.key === "Enter" || e.key === " ")) {
          e.preventDefault();
          setEditing(true);
        }
      }}
    >
      {display}
    </div>
  );
}

interface PartRowProps {
  part: ProposalPart;
  /** Parts changed on the code since the proposal was drafted. */
  stale: Set<ProposalPart>;
  label: ReactNode;
  ticked: Set<ProposalPart>;
  onToggle: (part: ProposalPart) => void;
  current: ReactNode;
  children: ReactNode;
}

function PartRow({ part, stale, label, ticked, onToggle, current, children }: PartRowProps) {
  return (
    <tr>
      <td>
        <input
          type="checkbox"
          checked={ticked.has(part)}
          onChange={() => onToggle(part)}
          aria-label={`Accept the ${part} change`}
        />
      </td>
      <td>
        {label}
        {stale.has(part) && <p className="warn">changed since drafted</p>}
      </td>
      <td className="part-current">{current}</td>
      <td className="part-proposed">{children}</td>
    </tr>
  );
}

function ScoreResults({ status, summary }: { status: ScoreStatus; summary: ProposalScoreSummary }) {
  const { before, after } = summary;
  const pct = (a: Agreement | undefined) => formatPercent(a?.percent_match);
  return (
    <div className="pp-results">
      {status === "running" && <p className="muted">Testing with Jev… {after?.n ?? 0} highlights scored so far.</p>}
      {(before || after) && status !== "running" && (
        <div className="pp-score">
          <div title="Jev's saved scores on the current wording, the same ones the code's agreement uses">
            <div className="muted">Current</div>
            <div className="pp-big pp-big-current">{pct(before)}</div>
          </div>
          <div title="Jev asked again with the proposed name, definition and rules">
            <div className="muted">Proposed</div>
            <div className="pp-big pp-big-proposed">{pct(after)}</div>
          </div>
          <div className="muted pp-kappa">
            <HoverTip tip={KAPPA_TIP}>
              kappa {formatKappa(before?.kappa)} → {formatKappa(after?.kappa)} ⓘ
            </HoverTip>
          </div>
          <div className="muted pp-n">match on {after?.n ?? before?.n ?? 0} highlights you judged</div>
        </div>
      )}
      {(summary.failed_requests ?? 0) > 0 && (
        <p className="warn">{summary.failed_requests} Jev requests failed; those highlights were skipped.</p>
      )}
      {(summary.missing_answers ?? 0) > 0 && <p className="warn">{summary.missing_answers} answers were missing.</p>}
      {status === "failed" && <p className="error">The Jev test failed{summary.error ? `: ${summary.error}` : "."}</p>}
    </div>
  );
}

interface OutlierListProps {
  title: string;
  items: ProposalOutlier[];
  codeId: number;
  rows: Map<number, Row>;
  activeCodes: CodeOut[];
  onChanged: RowChanged;
}

/** Each outlier is rejudged in place, since refining a code can change what belongs to it. The
 * eyebrow keeps the verdict the test was scored on. */
function OutlierList({ title, items, codeId, rows, activeCodes, onChanged }: OutlierListProps) {
  return (
    <div className="pp-outlier-list">
      <div className="muted">
        {title} ({items.length})
      </div>
      {items.length === 0 ? (
        <p className="muted">None.</p>
      ) : (
        <ul className="pp-rows">
          {items.map((o) => {
            const row = rows.get(o.highlight_id) ?? outlierRow(o);
            return (
            <li key={o.highlight_id} className="pp-row">
              <div className="eyebrow" title="Your verdict when tested · Jev's score under the current → the proposed wording">
                You said: {o.human === "applied" ? "Yes" : "No"} · Jev {o.current_p.toFixed(2)} → {o.proposed_p.toFixed(2)}
              </div>
              <div className="row-controls">
                <VerdictControl row={row} codeId={codeId} size="small" onChanged={onChanged} />
                <OtherCodes row={row} codeId={codeId} activeCodes={activeCodes} onChanged={(r) => onChanged(r, null)} />
              </div>
              <ClampText key={o.highlight_id} text={o.text} />
            </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** After a finished Jev test: the highlights the proposal newly gets wrong and still gets wrong. */
function Outliers({
  proposalId,
  codeId,
  rows,
  activeCodes,
  onChanged,
}: {
  proposalId: number;
  codeId: number;
  rows: Map<number, Row>;
  activeCodes: CodeOut[];
  onChanged: RowChanged;
}) {
  const [outliers, setOutliers] = useState<ProposalOutliers | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.proposalOutliers(proposalId).then(
      (o) => {
        if (!cancelled) setOutliers(o);
      },
      (err) => {
        if (!cancelled) setError(errorDetail(err));
      }
    );
    return () => {
      cancelled = true;
    };
  }, [proposalId]);

  if (error) return <p className="error">{error}</p>;
  if (!outliers) return <p className="muted">Loading what the proposal gets wrong…</p>;
  return (
    <div className="pp-outliers">
      <div className="pp-outlier-cols">
        <OutlierList title="Newly wrong" items={outliers.newly_wrong} codeId={codeId} rows={rows} activeCodes={activeCodes} onChanged={onChanged} />
        <OutlierList title="Still wrong" items={outliers.still_wrong} codeId={codeId} rows={rows} activeCodes={activeCodes} onChanged={onChanged} />
      </div>
      <p className="muted">
        {outliers.fixed} fixed · {outliers.agreeing} agreeing throughout
        {outliers.unscored > 0 ? ` · ${outliers.unscored} without an answer` : ""}. The numbers stay as tested; Test
        again to score your new verdicts.
      </p>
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
      onNotice("Proposal rolled back.");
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
