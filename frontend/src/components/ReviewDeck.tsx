import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, errorDetail } from "../lib/api";
import type { CodeOut, HistoryVerdict, Row } from "../lib/types";
import { isVerdict, planAction, verdictOf, type Verdict, type VerdictAction } from "../lib/verdict";
import ClampText from "./ClampText";
import VerdictControl from "./VerdictControl";

/** Verdicts carried past Next between pause cards. */
const PAUSE_EVERY = 10;
/** Matches the `.deck-card.out` transition in App.css. */
const SLIDE_MS = 260;

const KEY_ACTIONS: Record<string, VerdictAction> = { y: "yes", e: "edge", n: "no", s: "star", f: "facilitator" };
const VERDICT_WORDS: Record<Verdict, string> = { yes: "Yes", edge: "Edge case", no: "No" };

interface Props {
  codeId: number;
  threshold: number;
  /** The review's `deck`, patched in place after each change. */
  deck: Row[];
  /** The review's `deck_below`. */
  below: Row[];
  /** Every active code but this one, for "+ add code". */
  otherCodes: CodeOut[];
  sessionCount: number;
  /** After any change to a row; `action` is null for a chip (another code's verdict). */
  onRowChanged: (row: Row, action: VerdictAction | null) => void;
  onCheckDrift: () => void;
  /** The header's Find more for this code; throws the api error. */
  onFindMore: () => Promise<void>;
  /** Why Find more can't start now (another run is running), or null. */
  findMoreBlocked: string | null;
  /** A proposal's disagreements, outlined. */
  flagged: Set<number>;
  /** A new object per request: bring this highlight to the front (or open it below the deck). */
  focus: { id: number } | null;
}

function jevLine(row: Row, threshold: number): string {
  const p = row.ai_probability;
  if (p === null) return "Jev has no answer for this highlight";
  return `Jev said ${p.toFixed(2)} · ${p >= threshold ? "tagged" : "not tagged"}`;
}

function firstWords(text: string, n = 8): string {
  const words = text.trim().split(/\s+/);
  return words.length > n ? `${words.slice(0, n).join(" ")}…` : words.join(" ");
}

function historyLine(verdicts: HistoryVerdict[]): string {
  return verdicts
    .map((v) => `${v.applied ? (v.edge_case ? "edge" : "yes") : "no"} (v${v.version})`)
    .join(" → ");
}

function isEditable(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

/** The highlight text, scrolling inside a fixed height; the hint shows only on overflow. Keyed
 * by highlight, so the scroll position and measurement start fresh per card. */
function DeckText({ text }: { text: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [overflows, setOverflows] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setOverflows(el.scrollHeight > el.clientHeight + 2);
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [text]);
  return (
    <>
      <div ref={ref} className="deck-text">
        {text}
      </div>
      {overflows && <div className="deck-scrollhint">Scroll for the rest of this highlight ↓</div>}
    </>
  );
}

export default function ReviewDeck({
  codeId,
  threshold,
  deck,
  below,
  otherCodes,
  sessionCount,
  onRowChanged,
  onCheckDrift,
  onFindMore,
  findMoreBlocked,
  flagged,
  focus,
}: Props) {
  // The queue of highlight ids: unjudged deck cards in the review's order, skipped cards
  // re-queued at the end, cards brought back from the Judged strip spliced in at `pos`.
  const [order, setOrder] = useState<number[]>(() =>
    deck.filter((r) => r.human === null).map((r) => r.highlight_id)
  );
  const [pos, setPos] = useState(0);
  // Positions shown before the current one, for Back.
  const [trail, setTrail] = useState<number[]>([]);
  const [advanced, setAdvanced] = useState(0);
  const [pausing, setPausing] = useState(false);
  // The card sliding out after Next (a new object per Next, so each restarts the slide), and the
  // incoming card's start state.
  const [outgoing, setOutgoing] = useState<{ id: number } | null>(null);
  const [entering, setEntering] = useState(false);
  // Every deck row seen, newest version, so a card that leaves the deck (marked as a facilitator
  // turn) stays on screen while it is current.
  const [known, setKnown] = useState<Map<number, Row>>(() => new Map(deck.map((r) => [r.highlight_id, r])));
  const [seenDeck, setSeenDeck] = useState(deck);
  const [picking, setPicking] = useState(false);
  // Each highlight's actions (buttons, keys, chips) run one after another, so input is never
  // dropped and never races another action on the same card.
  const chains = useRef(new Map<number, Promise<void>>());
  // Highlights with a verdict in flight: Next counts them as judged (no re-queue, the pause counts).
  const verdictsInFlight = useRef(new Map<number, number>());
  const [error, setError] = useState<{ id: number; message: string } | null>(null);
  const [history, setHistory] = useState<Map<number, HistoryVerdict[]>>(new Map());
  const [belowOpen, setBelowOpen] = useState(false);
  const [findBusy, setFindBusy] = useState(false);
  const [findError, setFindError] = useState<string | null>(null);
  const [seenFocus, setSeenFocus] = useState(focus);

  if (deck !== seenDeck) {
    setSeenDeck(deck);
    setKnown((prev) => {
      const next = new Map(prev);
      for (const r of deck) next.set(r.highlight_id, r);
      return next;
    });
    // A run or an unmarked facilitator turn can add cards; they join the end of the queue.
    const queued = new Set(order);
    const fresh = deck.filter((r) => r.human === null && !queued.has(r.highlight_id)).map((r) => r.highlight_id);
    if (fresh.length > 0) setOrder([...order, ...fresh]);
  }

  // The newest rows for actions that run after a wait in their highlight's chain.
  const knownRef = useRef(known);
  useLayoutEffect(() => {
    knownRef.current = known;
  });

  const deckIds = new Set(deck.map((r) => r.highlight_id));
  const inDeck = (id: number) => deckIds.has(id) && known.get(id)?.facilitator !== true;
  const verdictInFlight = (id: number) => (verdictsInFlight.current.get(id) ?? 0) > 0;
  const isJudged = (id: number) => (known.get(id)?.human ?? null) !== null || verdictInFlight(id);
  const unjudged = deck.filter((r) => r.human === null && !r.facilitator);
  const judgedRows = deck.filter((r) => r.human !== null && !r.facilitator);
  const atEnd = pos >= order.length;
  const currentId = atEnd ? null : order[pos];
  const current = currentId === null ? undefined : known.get(currentId);
  const showCard = !pausing && current !== undefined;

  function bringToFront(id: number) {
    setOutgoing(null);
    setPausing(false);
    setPicking(false);
    setError(null);
    if (id !== currentId) setOrder([...order.slice(0, pos), id, ...order.slice(pos)]);
    setEntering(true);
  }

  if (focus !== seenFocus) {
    setSeenFocus(focus);
    if (focus) {
      if (deckIds.has(focus.id)) bringToFront(focus.id);
      else if (below.some((r) => r.highlight_id === focus.id)) setBelowOpen(true);
    }
  }

  useEffect(() => {
    if (focus) document.getElementById(`hl-${focus.id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [focus]);

  // The incoming card starts offset and transparent, then settles on the next frames.
  useEffect(() => {
    if (!entering) return;
    let inner = 0;
    const outer = requestAnimationFrame(() => {
      inner = requestAnimationFrame(() => setEntering(false));
    });
    return () => {
      cancelAnimationFrame(outer);
      cancelAnimationFrame(inner);
    };
  }, [entering]);

  useEffect(() => {
    if (!outgoing) return;
    const timer = setTimeout(() => {
      setOutgoing(null);
      setEntering(true);
    }, SLIDE_MS);
    return () => clearTimeout(timer);
  }, [outgoing]);

  const historyAsked = useRef(new Set<number>());
  const loadHistory = useCallback(
    (id: number) => {
      historyAsked.current.add(id);
      api.highlightHistory(codeId, id).then(
        (h) => setHistory((prev) => new Map(prev).set(id, h.verdicts)),
        (err) => console.warn(`Could not load verdict history for #${id}: ${errorDetail(err)}`)
      );
    },
    [codeId]
  );
  useEffect(() => {
    if (currentId !== null && !historyAsked.current.has(currentId)) loadHistory(currentId);
  }, [currentId, loadHistory]);

  function changed(row: Row, action: VerdictAction | null) {
    knownRef.current = new Map(knownRef.current).set(row.highlight_id, row);
    setKnown((prev) => new Map(prev).set(row.highlight_id, row));
    onRowChanged(row, action);
    if (action !== null && isVerdict(action, row)) loadHistory(row.highlight_id);
  }

  function next() {
    if (pausing) {
      setPausing(false);
      return;
    }
    if (currentId === null || !current) return;
    // A verdict still in flight counts: the request finishes in the background and patches its row.
    const carried = isJudged(currentId);
    let queue = order;
    // A skipped card goes to the back of the deck, once per pass.
    if (!carried && inDeck(currentId) && !order.slice(pos + 1).includes(currentId)) queue = [...queue, currentId];
    let p = pos + 1;
    const skip = (i: number) => !inDeck(queue[i]) || (isJudged(queue[i]) && queue.indexOf(queue[i]) < i);
    while (p < queue.length && skip(p)) p++;
    if (p >= queue.length) {
      const later = new Set(queue.slice(p));
      const missed = unjudged
        .map((r) => r.highlight_id)
        .filter((id) => id !== currentId && !later.has(id) && !verdictInFlight(id));
      if (missed.length > 0) queue = [...queue, ...missed];
    }
    if (queue !== order) setOrder(queue);
    setTrail([...trail, pos]);
    setPos(p);
    setPicking(false);
    if (carried) {
      const n = advanced + 1;
      setAdvanced(n);
      if (n % PAUSE_EVERY === 0) setPausing(true);
    }
    setOutgoing({ id: currentId });
  }

  function back() {
    setOutgoing(null);
    if (trail.length === 0) {
      setPausing(false);
      return;
    }
    setPos(trail[trail.length - 1]);
    setTrail(trail.slice(0, -1));
    setPausing(false);
    setPicking(false);
    setEntering(true);
  }

  /** Runs `work` after every earlier action on this highlight has settled. */
  function enqueue(id: number, work: () => Promise<void>, verdict: boolean) {
    const bump = (m: Map<number, number>, by: number) => {
      const n = (m.get(id) ?? 0) + by;
      const next = new Map(m);
      if (n > 0) next.set(id, n);
      else next.delete(id);
      return next;
    };
    if (verdict) verdictsInFlight.current = bump(verdictsInFlight.current, 1);
    const run = (chains.current.get(id) ?? Promise.resolve())
      .then(work)
      .catch((err) => setError({ id, message: errorDetail(err) }))
      .finally(() => {
        if (verdict) verdictsInFlight.current = bump(verdictsInFlight.current, -1);
        if (chains.current.get(id) === run) chains.current.delete(id);
      });
    chains.current.set(id, run);
  }

  /** A verdict control action (button or key) on a deck card, planned from the row as it stands
   * when its turn comes. */
  function act(id: number, action: VerdictAction) {
    const queued = knownRef.current.get(id);
    if (!queued) return;
    setError(null);
    const verdict = action !== "facilitator" && (action !== "star" || !queued.starred);
    enqueue(
      id,
      async () => {
        const row = knownRef.current.get(id);
        const plan = row && planAction(row, codeId, action);
        if (!plan) return;
        await plan.send();
        changed(plan.next, action);
      },
      verdict
    );
  }

  /** A chip: Yes or No for another code. */
  function judgeOther(id: number, other: { code_id: number; name: string }, applied: boolean) {
    setError(null);
    setPicking(false);
    enqueue(
      id,
      async () => {
        await api.judge({ code_id: other.code_id, highlight_ids: [id], applied });
        const row = knownRef.current.get(id);
        if (!row) return;
        const has = row.other_codes.some((c) => c.code_id === other.code_id);
        const others = has
          ? row.other_codes.map((c) => (c.code_id === other.code_id ? { ...c, final: applied } : c))
          : [...row.other_codes, { code_id: other.code_id, name: other.name, final: applied }];
        changed({ ...row, other_codes: others }, null);
      },
      false
    );
  }

  async function findMore() {
    setFindBusy(true);
    setFindError(null);
    try {
      await onFindMore();
    } catch (err) {
      setFindError(errorDetail(err));
    } finally {
      setFindBusy(false);
    }
  }

  // Read through a ref, updated at commit, so the listener always sees the latest render's state.
  const keyHandler = useRef<(e: KeyboardEvent) => void>(() => {});
  useLayoutEffect(() => {
    keyHandler.current = (e: KeyboardEvent) => {
      if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || isEditable(e.target)) return;
      if (e.key === "ArrowRight") {
        e.preventDefault();
        next();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        back();
      } else {
        const action = KEY_ACTIONS[e.key.toLowerCase()];
        if (action && showCard && currentId !== null) {
          e.preventDefault();
          act(currentId, action);
        }
      }
    };
  });
  useEffect(() => {
    const listener = (e: KeyboardEvent) => keyHandler.current(e);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, []);

  if (deck.length === 0 && below.length === 0) {
    return <p className="muted deck-empty">No highlights to judge yet. Run a sample or find more for this code.</p>;
  }

  const driftButton = (
    <button
      type="button"
      className="btn-primary"
      onClick={() => {
        onCheckDrift();
        setPausing(false);
      }}
      disabled={sessionCount === 0}
      title={sessionCount === 0 ? "Judge some highlights first" : undefined}
    >
      Check for drift
    </button>
  );

  function renderCard(row: Row, className: string) {
    const verdict = verdictOf(row);
    const applied = row.other_codes.filter((c) => c.final === true);
    const appliedIds = new Set(applied.map((c) => c.code_id));
    const pickable = otherCodes.filter((c) => !appliedIds.has(c.id));
    const past = history.get(row.highlight_id);
    const sliding = className.includes("out");
    return (
      <div
        id={`hl-${row.highlight_id}`}
        className={`deck-card${className}${flagged.has(row.highlight_id) ? " disagreement" : ""}`}
      >
        <div className="deck-num">#{row.highlight_id}</div>
        <DeckText key={row.highlight_id} text={row.text} />
        <div className="deck-chips">
          {applied.map((c) => (
            <span key={c.code_id} className="deck-chip">
              {c.name}
              <button
                type="button"
                onClick={() => judgeOther(row.highlight_id, c, false)}
                disabled={sliding}
                aria-label={`Remove ${c.name}`}
                title="Remove this code"
              >
                ×
              </button>
            </span>
          ))}
          {picking && !sliding ? (
            <select
              className="deck-addcode"
              value=""
              onChange={(e) => {
                const picked = pickable.find((c) => c.id === Number(e.target.value));
                if (picked) judgeOther(row.highlight_id, { code_id: picked.id, name: picked.name }, true);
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
            <button type="button" className="deck-addcode" onClick={() => setPicking(true)} disabled={sliding}>
              + add code
            </button>
          )}
        </div>
        <div className="deck-verdicts">
          <VerdictControl
            row={row}
            codeId={codeId}
            size="large"
            onChanged={changed}
            onAction={sliding ? () => {} : (action) => act(row.highlight_id, action)}
          />
          <span className="deck-jev">{verdict ? jevLine(row, threshold) : "Jev’s score shows after your verdict"}</span>
        </div>
        {past && past.length > 1 && <div className="deck-history">{historyLine(past)}</div>}
        {error?.id === row.highlight_id && !sliding && <p className="error">{error.message}</p>}
      </div>
    );
  }

  let slot;
  const outgoingRow = outgoing ? known.get(outgoing.id) : undefined;
  if (outgoingRow) {
    slot = renderCard(outgoingRow, " out");
  } else if (pausing) {
    slot = (
      <div className="deck-card deck-pause">
        <div className="deck-pause-title">You've judged {PAUSE_EVERY} more highlights.</div>
        <p className="muted">A good moment to see whether Jev's reading of this code has drifted from yours.</p>
        <div className="deck-pause-actions">
          {driftButton}
          <button type="button" className="btn-quiet" onClick={() => setPausing(false)}>
            Keep going
          </button>
        </div>
      </div>
    );
  } else if (current) {
    slot = renderCard(current, entering ? " in" : "");
  } else if (deck.length > 0) {
    slot = (
      <div className={`deck-card deck-pause${entering ? " in" : ""}`}>
        <div className="deck-pause-title">All {deck.length} judged</div>
        <div className="deck-pause-actions">
          {driftButton}
          <button
            type="button"
            className="btn-quiet"
            onClick={findMore}
            disabled={findBusy || findMoreBlocked !== null}
            title={findMoreBlocked ?? undefined}
          >
            Find more for this code
          </button>
        </div>
        {findError && <p className="error">{findError}</p>}
      </div>
    );
  }

  return (
    <div className="deck">
      {deck.length > 0 && (
        <>
          <div className="deck-meta muted">
            {unjudged.length > 0 ? `${unjudged.length} of ${deck.length} left` : `All ${deck.length} judged`}
          </div>
          {error && error.id !== (outgoingRow ? null : currentId) && (
            <p className="error">
              Could not save #{error.id}: {error.message}
            </p>
          )}
          {slot}
          <div className="deck-nav">
            <button type="button" className="btn-quiet" onClick={back} disabled={trail.length === 0 && !pausing}>
              ← Back
            </button>
            <button type="button" className="deck-next" onClick={next} disabled={!showCard && !pausing}>
              Next →
            </button>
          </div>
          <div className="deck-keys">Y yes · E edge case · N no · S star · F facilitator · ← back · → next</div>
          <details className="deck-strip">
            <summary>Judged ({judgedRows.length})</summary>
            {judgedRows.length === 0 ? (
              <p className="muted">Nothing judged yet.</p>
            ) : (
              <ul>
                {judgedRows.map((r) => {
                  const v = verdictOf(r);
                  return (
                    <li key={r.highlight_id}>
                      <button type="button" className="deck-strip-row" onClick={() => bringToFront(r.highlight_id)}>
                        <span className={`deck-pill deck-pill-${v}`}>
                          {v && VERDICT_WORDS[v]}
                          {r.starred ? " ★" : ""}
                        </span>
                        <span>{firstWords(r.text)}</span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </details>
        </>
      )}
      {below.length > 0 && (
        <details className="deck-below" open={belowOpen} onToggle={(e) => setBelowOpen(e.currentTarget.open)}>
          <summary>Below threshold ({below.length})</summary>
          <ul>
            {below.map((r) => (
              <li
                key={r.highlight_id}
                id={`hl-${r.highlight_id}`}
                className={`deck-below-row${flagged.has(r.highlight_id) ? " disagreement" : ""}`}
              >
                <div className="deck-below-meta muted">
                  #{r.highlight_id}
                  {r.human !== null && ` · ${jevLine(r, threshold)}`}
                </div>
                <ClampText key={r.highlight_id} text={r.text} />
                <VerdictControl row={r} codeId={codeId} size="small" onChanged={(row, action) => onRowChanged(row, action)} />
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
