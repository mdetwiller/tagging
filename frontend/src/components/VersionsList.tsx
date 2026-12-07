import { useState } from "react";
import type { CodeVersion, CodeVersionChange } from "../lib/types";
import { wordDiff } from "../lib/wordDiff";

const FIELD_NAMES: Record<string, string> = {
  name: "Name",
  definition: "Definition",
  threshold: "Threshold",
  include: "Include rules",
  exclude: "Exclude rules",
  status: "Status",
  parent_code_id: "Parent",
  created: "Created",
};

function formatDate(at: string): string {
  const d = new Date(at);
  return Number.isNaN(d.getTime()) ? at : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function Change({ change }: { change: CodeVersionChange }) {
  const pieces = wordDiff(change.before ?? "", change.after ?? "");
  return (
    <div className="vl-change">
      <div className="vl-field">{FIELD_NAMES[change.field] ?? change.field}</div>
      <div className="vl-diff">
        {pieces.map((p, i) =>
          p.kind === "added" ? (
            <ins key={i}>{p.text}</ins>
          ) : p.kind === "removed" ? (
            <del key={i}>{p.text}</del>
          ) : (
            <span key={i}>{p.text}</span>
          )
        )}
      </div>
    </div>
  );
}

/** The code's versions, newest first; opening one shows its changes word by word. */
export default function VersionsList({ versions }: { versions: CodeVersion[] }) {
  const [openVersion, setOpenVersion] = useState<number | null>(null);
  return (
    <div className="versions-list">
      <div className="vl-title">Versions of this code</div>
      <ul>
        {[...versions].reverse().map((v) => {
          const isOpen = openVersion === v.version;
          const canOpen = v.changes.length > 0;
          return (
            <li key={v.version}>
              <button
                className="vl-row"
                aria-expanded={canOpen ? isOpen : undefined}
                disabled={!canOpen}
                onClick={() => setOpenVersion(isOpen ? null : v.version)}
              >
                {canOpen && <span className="vl-caret">{isOpen ? "▾" : "▸"}</span>}v{v.version} · {formatDate(v.at)} ·{" "}
                {v.summary}
              </button>
              {isOpen && (
                <div className="vl-changes">
                  {v.changes.map((c, i) => (
                    <Change key={i} change={c} />
                  ))}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
