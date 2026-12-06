import { useState } from "react";
import type { CodeVersion, CodeVersionChange } from "../lib/types";

type Piece = { kind: "same" | "added" | "removed"; text: string };

/** Each word with the whitespace that follows it in the text. */
function words(text: string): { word: string; sep: string }[] {
  return [...text.matchAll(/(\S+)(\s*)/g)].map((m) => ({ word: m[1], sep: m[2] }));
}

/** A word-level diff of `before` and `after` by longest common subsequence. Whitespace is kept
 * outside the changed words, so a struck word and the word added after it stay apart. */
function wordDiff(before: string, after: string): Piece[] {
  const a = words(before);
  const b = words(after);
  // lcs[i][j]: the longest common subsequence of a[i:] and b[j:].
  const lcs = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      lcs[i][j] = a[i].word === b[j].word ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const out: Piece[] = [];
  const push = (kind: Piece["kind"], text: string) => {
    if (text === "") return;
    const last = out[out.length - 1];
    if (last && last.kind === kind) last.text += text;
    else out.push({ kind, text });
  };
  // A word with no whitespace after it in its own text (the last one) still gets one space to part it.
  const removed = (w: { word: string; sep: string }) => {
    const last = out[out.length - 1];
    if (last && !/\s$/.test(last.text)) push("same", " ");
    push("removed", w.word);
    push("same", w.sep === "" ? " " : w.sep);
  };
  const kept = (kind: "same" | "added", w: { word: string; sep: string }) => {
    push(kind, w.word);
    push("same", w.sep);
  };
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i].word === b[j].word) {
      kept("same", b[j]);
      i++;
      j++;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      removed(a[i++]);
    } else {
      kept("added", b[j++]);
    }
  }
  while (i < a.length) removed(a[i++]);
  while (j < b.length) kept("added", b[j++]);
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
