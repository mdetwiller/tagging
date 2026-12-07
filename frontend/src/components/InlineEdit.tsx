import { useRef, useState, type KeyboardEvent } from "react";
import { errorDetail } from "../lib/api";

interface Props {
  value: string;
  /** Saves the new value; a thrown error is shown inline and editing stays open. */
  onSave: (value: string) => Promise<void>;
  /** A message when the draft can't be saved, else null. */
  validate?: (value: string) => string | null;
  /** A textarea saved with Ctrl/Cmd+Enter or blur, instead of a one-line input saved with Enter. */
  multiline?: boolean;
  className?: string;
  label: string;
}

/** Text that turns into a field on click. Enter (Ctrl/Cmd+Enter when multiline) or blur saves,
 * Escape cancels; an unchanged value just closes. */
export default function InlineEdit({ value, onSave, validate, multiline = false, className = "", label }: Props) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Enter saves and then unmounts the field, whose blur must not save a second time.
  const closing = useRef(false);

  function open() {
    if (editing) return;
    closing.current = false;
    setDraft(value);
    setError(null);
    setEditing(true);
  }

  function cancel() {
    closing.current = true;
    setError(null);
    setEditing(false);
  }

  async function save() {
    if (closing.current || saving) return;
    const invalid = validate?.(draft) ?? null;
    if (invalid) {
      setError(invalid);
      return;
    }
    if (draft === value) {
      cancel();
      return;
    }
    closing.current = true;
    setSaving(true);
    setError(null);
    try {
      await onSave(draft);
      setEditing(false);
    } catch (err) {
      closing.current = false;
      setError(errorDetail(err));
    } finally {
      setSaving(false);
    }
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) {
    if (e.key === "Escape") {
      e.preventDefault();
      cancel();
    } else if (e.key === "Enter" && (!multiline || e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      save();
    }
  }

  if (!editing) {
    return (
      <span
        className={`inline-edit ${className}`}
        role="button"
        tabIndex={0}
        title={`Click to edit the ${label}`}
        onClick={open}
        onKeyDown={(e) => {
          if (e.key === "Enter") open();
        }}
      >
        {value}
      </span>
    );
  }

  const fieldProps = {
    className: `inline-edit-field ${className}`,
    value: draft,
    autoFocus: true,
    disabled: saving,
    "aria-label": label,
    "aria-invalid": error !== null,
    onKeyDown,
    onBlur: () => save(),
  };
  return (
    <span className="inline-edit-wrap">
      {multiline ? (
        <textarea rows={4} {...fieldProps} onChange={(e) => setDraft(e.target.value)} />
      ) : (
        <input size={Math.max(4, draft.length + 1)} {...fieldProps} onChange={(e) => setDraft(e.target.value)} />
      )}
      {error && <span className="error inline-edit-error">{error}</span>}
    </span>
  );
}
