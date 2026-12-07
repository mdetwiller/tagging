import { useState } from "react";
import { errorDetail } from "../lib/api";
import type { CodeOut, Row } from "../lib/types";
import { planOtherCode, type OtherCode } from "../lib/verdict";

interface Props {
  row: Row;
  /** The code being reviewed; it never shows as a chip or in "+ add code". */
  codeId: number;
  /** The codebook's active codes. */
  activeCodes: CodeOut[];
  size?: "large" | "small";
  disabled?: boolean;
  /** Hands each chip action to the caller instead of sending it here, so a caller with its own
   * queue (the deck) runs it in that queue. `onChanged` is then not called. */
  onAct?: (other: OtherCode, applied: boolean) => void;
  /** The row with its `other_codes` patched, once the verdict on the other code is saved. */
  onChanged?: (row: Row) => void;
}

/** The highlight's other codes: a chip per other code whose final is yes (× records a No for
 * it) and "+ add code", a picker of the other active codes (choosing one records a Yes). */
export default function OtherCodes({ row, codeId, activeCodes, size = "small", disabled = false, onAct, onChanged }: Props) {
  const [picking, setPicking] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const applied = row.other_codes.filter((c) => c.final === true && c.code_id !== codeId);
  const appliedIds = new Set(applied.map((c) => c.code_id));
  const pickable = activeCodes.filter((c) => c.id !== codeId && !appliedIds.has(c.id));
  const off = disabled || sending;

  async function judge(other: OtherCode, yes: boolean) {
    setPicking(false);
    if (onAct) {
      onAct(other, yes);
      return;
    }
    const plan = planOtherCode(row, other, yes);
    setSending(true);
    setError(null);
    try {
      await plan.send();
      onChanged?.(plan.next);
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setSending(false);
    }
  }

  return (
    <div className={`other-codes oc-${size}`}>
      {applied.map((c) => (
        <span key={c.code_id} className="oc-chip">
          {c.name}
          <button
            type="button"
            onClick={() => judge(c, false)}
            disabled={off}
            aria-label={`Remove ${c.name}`}
            title="Remove this code"
          >
            ×
          </button>
        </span>
      ))}
      {picking && !off ? (
        <select
          className="oc-add"
          value=""
          onChange={(e) => {
            const picked = pickable.find((c) => c.id === Number(e.target.value));
            if (picked) judge({ code_id: picked.id, name: picked.name }, true);
          }}
          onBlur={() => setPicking(false)}
          autoFocus
          aria-label="Add a code"
        >
          <option value="">Choose a code…</option>
          {pickable.map((c) => (
            <option key={c.id} value={String(c.id)}>
              {c.name}
            </option>
          ))}
        </select>
      ) : (
        <button type="button" className="oc-add" onClick={() => setPicking(true)} disabled={off || pickable.length === 0}>
          + add code
        </button>
      )}
      {error && <span className="error oc-error">{error}</span>}
    </div>
  );
}
