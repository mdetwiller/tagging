import type { BulkOverviewEntry } from "./types";

export type CodeStage = "reviewing" | "ready" | "tagged" | "finished" | "out_of_date";

/** Where a code stands, from its bulk overview entry. Complete wins over the bulk state. */
export function stageOf(entry: BulkOverviewEntry): CodeStage {
  if (entry.complete) return "finished";
  switch (entry.state) {
    case "locked":
      return "reviewing";
    case "ready":
    case "interrupted":
      return "ready";
    case "done":
    case "running":
      return "tagged";
    case "stale":
      return "out_of_date";
  }
}
