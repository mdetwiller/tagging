import { useState } from "react";
import type { CodeVersion, CodeVersionChange } from "../lib/types";

type Piece = { kind: "same" | "added" | "removed"; text: string };

/** Words and the whitespace between them, so joining the pieces gives the text back. */
function tokens(text: string): string[] {
  return text.split(/(\s+)/).filter((t) => t !== "");
}

/** A word-level diff of `before` and `after` by longest common subsequence. */
function wordDiff(before: string, after: string): Piece[] {
  const a = tokens(before);
  const b = tokens(after);
  // lcs[i][j]: the longest common subsequence of a[i:] and b[j:].
  const lcs = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const out: Piece[] = [];
  const push = (kind: Piece["kind"], text: string) => {
    const last = out[out.length - 1];
    if (last && last.kind === kind) last.text += text;
    else out.push({ kind, text });
  };
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      push("same", a[i]);
      i++;
      j++;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      push("removed", a[i++]);
    } else {
      push("added", b[j++]);
    }
  }
  while (i < a.length) push("removed", a[i++]);
  while (j < b.length) push("added", b[j++]);
  return out;
}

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
