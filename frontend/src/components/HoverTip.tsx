import { useId, useState, type ReactNode } from "react";

/** A tooltip that opens at once on hover or keyboard focus, unlike a native `title`, which
 * waits about a second. It stays open while the pointer is over the tip itself and closes
 * on Escape (WCAG 1.4.13). */
export default function HoverTip({ tip, children }: { tip: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <span
      className="hover-tip"
      onPointerEnter={() => setOpen(true)}
      onPointerLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      onBlur={() => setOpen(false)}
      onKeyDown={(e) => {
        if (e.key === "Escape") setOpen(false);
      }}
    >
      <span className="hover-tip-trigger" tabIndex={0} aria-describedby={id}>
        {children}
      </span>
      <span id={id} role="tooltip" className="hover-tip-bubble" hidden={!open}>
        {tip}
      </span>
    </span>
  );
}
