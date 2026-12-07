import { useState } from "react";
import { api, errorDetail } from "../lib/api";
import type { Codebook, CodeOut } from "../lib/types";

interface Props {
  codebook: Codebook;
  /** From GET /runs/overview; null until it loads. */
  sampleSize: number | null;
  /** True while any run is running (only one Jev job runs at a time). */
  running: boolean;
  onChanged: () => Promise<void>;
  onStartSample: () => Promise<void>;
  /** The sample run started: the tester goes on to the code list. */
  onStarted: () => void;
}

/** The tester's first screen (design 5.1): shape the topic list, then run the first sample. */
export default function GettingStarted({ codebook, sampleSize, running, onChanged, onStartSample, onStarted }: Props) {
  // Topics deleted on this visit stay listed, struck through, so Undo is there until the page is left.
  const [deletedIds, setDeletedIds] = useState<number[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  const topics = codebook.codes.filter((c) => c.status === "ACTIVE" || deletedIds.includes(c.id));
  const activeCount = topics.filter((c) => c.status === "ACTIVE").length;

  async function setStatus(code: CodeOut, status: "ACTIVE" | "RETIRED") {
    setBusyId(code.id);
    setError(null);
    try {
      await api.editCode(code.id, { status });
      if (status === "RETIRED") setDeletedIds((ids) => (ids.includes(code.id) ? ids : [...ids, code.id]));
      await onChanged();
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setBusyId(null);
    }
  }

  async function start() {
    setStarting(true);
    setError(null);
    try {
      await onStartSample();
      onStarted();
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setStarting(false);
    }
  }

  return (
    <div className="gs">
      <h2>Start with the topics</h2>
      <p className="muted gs-intro">
        These are the high-level topics everyone starts from. Delete any that don't fit and add any you think are
        missing. Then run a sample so Jev can make its first calls.
      </p>
      <div className="gs-topics">
        {topics.map((code) => {
          const gone = code.status !== "ACTIVE";
          return (
            <div key={code.id} className={`gs-topic${gone ? " gone" : ""}`}>
              <span className="gs-name">{code.name}</span>
              <span className="gs-def">{code.definition}</span>
              <button
                className="btn-quiet"
                onClick={() => setStatus(code, gone ? "ACTIVE" : "RETIRED")}
                disabled={busyId !== null}
              >
                {gone ? "Undo" : "Delete"}
              </button>
            </div>
          );
        })}
      </div>
      <AddTopic onAdded={onChanged} />
      {error && <p className="error">{error}</p>}
      <div className="gs-run">
        <button
          className="btn-primary"
          onClick={start}
          disabled={starting || running || sampleSize === null || activeCount === 0}
        >
          Run sample ({sampleSize ?? 200} highlights)
        </button>
        <span className="muted">
          {activeCount} {activeCount === 1 ? "topic" : "topics"}
        </span>
      </div>
    </div>
  );
}

function AddTopic({ onAdded }: { onAdded: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [definition, setDefinition] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function add() {
    setSaving(true);
    setError(null);
    try {
      await api.addCode({ name: name.trim(), definition: definition.trim(), parent_code_id: null });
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
      <div className="gs-add">
        <button className="btn-quiet" onClick={() => setOpen(true)}>
          + Add topic
        </button>
      </div>
    );
  }
  return (
    <div className="gs-add gs-add-form">
      <input placeholder="Topic name" value={name} onChange={(e) => setName(e.target.value)} autoFocus />
      <textarea
        rows={2}
        placeholder="One-line definition"
        value={definition}
        onChange={(e) => setDefinition(e.target.value)}
      />
      <div>
        <button className="btn-quiet" onClick={add} disabled={saving || !name.trim()}>
          {saving ? "Adding…" : "Add"}
        </button>{" "}
        <button className="btn-quiet" onClick={() => setOpen(false)} disabled={saving}>
          Cancel
        </button>
      </div>
      {error && <p className="error">{error}</p>}
    </div>
  );
}
