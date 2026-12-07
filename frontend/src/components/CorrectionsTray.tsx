import { useState } from "react";

export interface TrayCode {
  id: number;
  name: string;
  /** The overview's `corrections`, the same count as the code header's flag. */
  corrections: number;
}

interface Props {
  /** Finished codes with at least one correction, by name. */
  codes: TrayCode[];
  /** A line was clicked: open that code's page with its corrections listed. */
  onOpen: (codeId: number) => void;
}

/** "N corrections waiting ▸": opens a line per finished code with corrections; each opens that
 * code's corrections in its header. */
export default function CorrectionsTray({ codes, onOpen }: Props) {
  const [open, setOpen] = useState(false);
  const total = codes.reduce((sum, c) => sum + c.corrections, 0);
  if (total === 0) return null;

  return (
    <div className="corrections-tray">
      <button className="tray-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        {total} {total === 1 ? "correction" : "corrections"} waiting {open ? "▾" : "▸"}
      </button>
      {open && (
        <ul className="tray-codes">
          {codes.map((c) => (
            <li key={c.id}>
              <button className="link tray-code" onClick={() => onOpen(c.id)}>
                {c.name} · {c.corrections}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
