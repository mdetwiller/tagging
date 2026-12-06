import { useMemo, useState } from "react";
import { api, errorDetail } from "../lib/api";
import { stageOf } from "../lib/stage";
import type { BulkOverview, BulkOverviewEntry, Codebook, CodeEdit, CodeOut } from "../lib/types";
import { CountPill, StatusDot, UnlockDots } from "./CodeStatus";
import CorrectionsTray from "./CorrectionsTray";

interface Props {
  codebook: Codebook;
  selectedCodeId: number | null;
  onSelect: (id: number) => void;
  onEdited: () => Promise<void>;
  /** Each active code's bulk state, from GET /bulk/overview; null until it loads. */
  bulkOverview: BulkOverview | null;
  /** The amber flag was clicked: open the code's page with its corrections listed. */
  onOpenCorrections: (codeId: number) => void;
  /** A verdict was given in the corrections tray. */
  onJudged: () => void;
}

const FINISHED_OPEN_KEY = "tagging.finishedOpen";

function readFinishedOpen(): boolean {
  try {
    return localStorage.getItem(FINISHED_OPEN_KEY) === "1";
  } catch {
    return false;
  }
}

function writeFinishedOpen(on: boolean): void {
  try {
    localStorage.setItem(FINISHED_OPEN_KEY, on ? "1" : "0");
  } catch {
    // Storage may be blocked; the toggle still works for this page load.
  }
}

interface ListedCode {
  code: CodeOut;
  child: boolean;
}

export default function CodeList({ codebook, selectedCodeId, onSelect, onEdited, bulkOverview, onOpenCorrections, onJudged }: Props) {
  const [finishedOpen, setFinishedOpen] = useState(readFinishedOpen);
  const [retiredOpen, setRetiredOpen] = useState(false);

  const listed: ListedCode[] = useMemo(
    () => codebook.codes.flatMap((p) => [{ code: p, child: false }, ...p.children.map((c) => ({ code: c, child: true }))]),
    [codebook]
  );
  const thresholds = useMemo(() => Object.fromEntries(listed.map(({ code }) => [code.id, code.threshold])), [listed]);

  const entryOf = (id: number) => bulkOverview?.[String(id)];
  const active = listed.filter(({ code }) => code.status === "ACTIVE");
  const finished = active.filter(({ code }) => entryOf(code.id)?.complete === true);
  const inProgress = active.filter(({ code }) => entryOf(code.id)?.complete !== true);
  const retired = listed.filter(({ code }) => code.status !== "ACTIVE");

  function toggleFinished() {
    writeFinishedOpen(!finishedOpen);
    setFinishedOpen(!finishedOpen);
  }

  const row = ({ code, child }: ListedCode) => (
    <CodeRow
      key={code.id}
      code={code}
      child={child}
      entry={entryOf(code.id)}
      selected={code.id === selectedCodeId}
      onSelect={onSelect}
      onEdited={onEdited}
      onOpenCorrections={onOpenCorrections}
    />
  );

  const percentDone = active.length === 0 ? 0 : (finished.length / active.length) * 100;

  return (
    <section className="panel codes">
      <div className="muted cl-caption">{codebook.name}</div>
      <div className="cl-bar" role="progressbar" aria-valuemin={0} aria-valuemax={active.length} aria-valuenow={finished.length}>
        <div style={{ width: `${percentDone}%` }} />
      </div>
      <div className="muted cl-caption">
        {finished.length} of {active.length} codes finished
      </div>
      <div className="cl-group">In progress</div>
      <div className="cl-rows">{inProgress.map(row)}</div>
      {finished.length > 0 && (
        <>
          <button className="cl-group" aria-expanded={finishedOpen} onClick={toggleFinished}>
            {finishedOpen ? "▾" : "▸"} Finished ({finished.length})
          </button>
          {finishedOpen && <div className="cl-rows">{finished.map(row)}</div>}
        </>
      )}
      <CorrectionsTray thresholds={thresholds} refreshKey={bulkOverview} onJudged={onJudged} />
      {retired.length > 0 && (
        <>
          <button className="cl-group" aria-expanded={retiredOpen} onClick={() => setRetiredOpen((o) => !o)}>
            {retiredOpen ? "▾" : "▸"} Retired ({retired.length})
          </button>
          {retiredOpen && <div className="cl-rows">{retired.map(row)}</div>}
        </>
      )}
      <NewCodeForm onAdded={onEdited} />
    </section>
  );
}

/** The count column: unlock dots while reviewing or ready, else a pill of highlights tagged. */
function CountCell({ entry }: { entry: BulkOverviewEntry }) {
  const stage = stageOf(entry);
  if (stage === "reviewing" || stage === "ready") {
    const steps = Math.max(entry.unlock.judged_since_refinement, entry.unlock.streak);
    return <UnlockDots count={steps} ready={stage === "ready"} />;
  }
  return <CountPill count={entry.tags} stage={stage} />;
}

function AgreementCell({ entry }: { entry: BulkOverviewEntry }) {
  const { n, percent_match } = entry.agreement;
  return (
    <span className="cl-pct" title={`${n} ${n === 1 ? "verdict" : "verdicts"} since the last change`}>
      {percent_match === null ? "—" : `${Math.round(percent_match * 100)}%`}
    </span>
  );
}

interface RowProps {
  code: CodeOut;
  child: boolean;
  entry: BulkOverviewEntry | undefined;
  selected: boolean;
  onSelect: (id: number) => void;
  onEdited: () => Promise<void>;
  onOpenCorrections: (codeId: number) => void;
}

function CodeRow({ code, child, entry, selected, onSelect, onEdited, onOpenCorrections }: RowProps) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(code.name);
  const [definition, setDefinition] = useState(code.definition);
  const [threshold, setThreshold] = useState(String(code.threshold));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const retired = code.status === "RETIRED";
  const flagged = entry?.complete === true && entry.warn;

  function startEditing() {
    setName(code.name);
    setDefinition(code.definition);
    setThreshold(String(code.threshold));
    setError(null);
    setEditing(true);
  }

  async function patch(changes: CodeEdit): Promise<boolean> {
    if (Object.keys(changes).length === 0) return true;
    setSaving(true);
    setError(null);
    try {
      await api.editCode(code.id, changes);
      await onEdited();
      return true;
    } catch (err) {
      setError(errorDetail(err));
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function save() {
    const changes: CodeEdit = {};
    if (name.trim() !== code.name) changes.name = name.trim();
    if (definition !== code.definition) changes.definition = definition;
    const t = Number(threshold);
    if (threshold.trim() === "" || Number.isNaN(t)) {
      setError("Threshold must be a number from 0 to 1.");
      return;
    }
    if (t !== code.threshold) changes.threshold = t;
    if (await patch(changes)) setEditing(false);
  }

  return (
    <div className={`cl-row${selected ? " selected" : ""}${retired ? " retired" : ""}`}>
      <div className="cl-line">
        <span className="cl-status">{entry && <StatusDot status={stageOf(entry)} />}</span>
        <button className={`cl-name${child ? " child" : ""}`} onClick={() => onSelect(code.id)} title={code.definition}>
          {code.name}
        </button>
        <span className="cl-flag">
          {flagged && (
            <button
              className="cl-flag-btn"
              title={`${entry.corrections} ${entry.corrections === 1 ? "correction" : "corrections"}`}
              aria-label={`${entry.corrections} corrections`}
              onClick={() => onOpenCorrections(code.id)}
            >
              ⚑
            </button>
          )}
        </span>
        <span className="cl-count">{entry && <CountCell entry={entry} />}</span>
        {entry ? <AgreementCell entry={entry} /> : <span className="cl-pct" />}
      </div>
      {selected && (
        <div className="code-actions">
          {!editing && (
            <button onClick={startEditing} disabled={saving}>
              Edit
            </button>
          )}{" "}
          <button onClick={() => patch({ status: retired ? "ACTIVE" : "RETIRED" })} disabled={saving}>
            {retired ? "Unretire" : "Retire"}
          </button>
        </div>
      )}
      {selected && editing && (
        <div className="code-editor">
          <label>
            Name
            <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label>
            Definition
            <textarea rows={4} value={definition} onChange={(e) => setDefinition(e.target.value)} />
          </label>
          <label>
            Threshold
            <input
              type="number"
              min={0}
              max={1}
              step={0.05}
              value={threshold}
              onChange={(e) => setThreshold(e.target.value)}
            />
          </label>
          <div>
            <button onClick={save} disabled={saving}>
              {saving ? "Saving…" : "Save"}
            </button>{" "}
            <button onClick={() => setEditing(false)} disabled={saving}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {error && <p className="error">{error}</p>}
    </div>
  );
}

function NewCodeForm({ onAdded }: { onAdded: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [definition, setDefinition] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function add() {
    setSaving(true);
    setError(null);
    try {
      await api.addCode({ name, definition, parent_code_id: null });
      setName("");
      setDefinition("");
      setOpen(false);
      await onAdded();
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setSaving(false);
    }
  }

  if (!open) {
    return (
      <button className="add-code-button" onClick={() => setOpen(true)}>
        + code
      </button>
    );
  }
  return (
    <div className="code-editor new-code">
      <label>
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} autoFocus />
      </label>
      <label>
        Definition
        <textarea rows={3} value={definition} onChange={(e) => setDefinition(e.target.value)} />
      </label>
      <div>
        <button onClick={add} disabled={saving || !name.trim()}>
          {saving ? "Adding…" : "Add"}
        </button>{" "}
        <button onClick={() => setOpen(false)} disabled={saving}>
          Cancel
        </button>
      </div>
      {error && <p className="error">{error}</p>}
    </div>
  );
}
