/** Where the review deck of each code was left, kept per code in sessionStorage, so leaving a
 * code (or reloading the tab) and coming back reopens the same card. */

import type { Row } from "./types";
import { scopedKey } from "./storage";

export type DeckPosition = {
  /** Highlight ids in the order the deck shows them; may repeat a skipped card. */
  order: number[];
  /** Index into order of the card on screen; order.length means the end card. */
  pos: number;
  /** Earlier positions, for Back. */
  trail: number[];
  /** Next presses that carried a verdict, for the pause card. */
  advanced: number;
  belowOpen: boolean;
};

const key = (codeId: number) => scopedKey(`tagging.deck.${codeId}`);

const isIntList = (x: unknown): x is number[] => Array.isArray(x) && x.every((n) => Number.isInteger(n));

export function readDeckPosition(codeId: number): DeckPosition | null {
  try {
    const p = JSON.parse(sessionStorage.getItem(key(codeId)) ?? "null") as Record<string, unknown> | null;
    if (p && isIntList(p.order) && isIntList(p.trail) && Number.isInteger(p.pos) && Number.isInteger(p.advanced)) {
      return { order: p.order, pos: p.pos as number, trail: p.trail, advanced: p.advanced as number, belowOpen: p.belowOpen === true };
    }
  } catch {
    // Unreadable: start from the top.
  }
  return null;
}

export function saveDeckPosition(codeId: number, position: DeckPosition): void {
  try {
    sessionStorage.setItem(key(codeId), JSON.stringify(position));
  } catch {
    // Storage full or blocked: the deck just starts from the top next time.
  }
}

/** The saved position laid over the deck as it is now: cards that left the deck (moved below
 * the threshold, marked as a facilitator turn) are dropped, so a card that left is replaced by
 * the one after it, and unjudged cards new to the deck join the end. With nothing saved, the
 * unjudged cards in the deck's order from the top. */
export function restoreDeckPosition(saved: DeckPosition | null, deck: Row[]): DeckPosition {
  const unjudged = deck.filter((r) => r.human === null && !r.facilitator).map((r) => r.highlight_id);
  if (!saved) return { order: unjudged, pos: 0, trail: [], advanced: 0, belowOpen: false };
  const inDeck = new Set(deck.filter((r) => !r.facilitator).map((r) => r.highlight_id));
  const keep = saved.order.map((id) => inDeck.has(id));
  // The new index of old index i: how many kept cards come before it.
  const before: number[] = [0];
  keep.forEach((k, i) => before.push(before[i] + (k ? 1 : 0)));
  const order = saved.order.filter((_, i) => keep[i]);
  const pos = before[Math.min(Math.max(saved.pos, 0), saved.order.length)];
  const trail = saved.trail.filter((i) => i >= 0 && i < keep.length && keep[i]).map((i) => before[i]);
  const listed = new Set(order);
  const fresh = unjudged.filter((id) => !listed.has(id));
  return { order: [...order, ...fresh], pos, trail, advanced: saved.advanced, belowOpen: saved.belowOpen };
}
