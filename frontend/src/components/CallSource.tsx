import type { CallSource, Row } from "../lib/types";

const LABELS: Record<CallSource, { label: string; title: string }> = {
  sample: { label: "Sample", title: "Jev's score comes from the sample (or a rerun of it)" },
  find_more: { label: "Find more", title: "Jev's score comes from a Find more run" },
  bulk: { label: "Bulk", title: "Jev's score comes from the bulk run" },
  proposal: { label: "Proposal test", title: "Jev's score comes from an accepted proposal's test" },
};

/** Where the Jev score shown on a row came from, as a small tag beside it. */
export default function CallSourceTag({ row }: { row: Row }) {
  if (row.call_source === null || row.ai_probability === null) return null;
  const { label, title } = LABELS[row.call_source];
  return (
    <span className={`call-src call-src-${row.call_source}`} title={title}>
      {label}
    </span>
  );
}
