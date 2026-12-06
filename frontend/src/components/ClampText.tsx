import { useEffect, useRef, useState } from "react";

interface ClampTextProps {
  text: string;
  lines?: number;
}

/** Text clamped to `lines` lines with a "more" / "less" toggle that shows only when the text is
 * cut off. Clicking the text toggles too, unless the click ended a text selection. */
export default function ClampText({ text, lines = 2 }: ClampTextProps) {
  const [open, setOpen] = useState(false);
  const [cut, setCut] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const body = bodyRef.current;
    if (!body || open) return;
    const measure = () => setCut(body.scrollHeight > body.clientHeight + 2);
    const observer = new ResizeObserver(measure);
    observer.observe(body);
    return () => observer.disconnect();
  }, [open, text, lines]);

  function toggleFromText() {
    if (!cut) return;
    if (window.getSelection()?.toString()) return;
    setOpen((o) => !o);
  }

  return (
    <div className={`clamp${open ? " open" : ""}${cut ? " cut" : ""}`}>
      <div
        ref={bodyRef}
        className="clamp-body"
        style={open ? undefined : { WebkitLineClamp: lines, lineClamp: lines }}
        onClick={toggleFromText}
      >
        {text}
      </div>
      {cut && (
        <button type="button" className="clamp-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          {open ? "less" : "more"}
        </button>
      )}
    </div>
  );
}
