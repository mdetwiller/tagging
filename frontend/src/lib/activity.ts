import { useEffect } from "react";
import { api } from "./api";

const TICK_MS = 15_000;
const SEND_EVERY_MS = 60_000;
// Reading a long highlight without touching anything still counts as active up to this long.
const IDLE_AFTER_MS = 120_000;
const INPUT_EVENTS = ["pointerdown", "pointermove", "keydown", "wheel", "scroll", "touchstart"] as const;

/** While enabled, counts the time the tab is visible and was used in the last two minutes, and
 * sends it to POST /activity about once a minute and when the tab is hidden or closed. */
export function useActivityPings(enabled: boolean): void {
  useEffect(() => {
    if (!enabled) return;
    let lastInput = Date.now();
    let lastSent = Date.now();
    let pendingSeconds = 0;
    const onInput = () => {
      lastInput = Date.now();
    };
    const flush = () => {
      lastSent = Date.now();
      if (pendingSeconds < 1) return;
      const seconds = Math.round(pendingSeconds);
      pendingSeconds = 0;
      api.activity(seconds).catch(() => {});
    };
    const tick = window.setInterval(() => {
      const now = Date.now();
      if (document.visibilityState === "visible" && now - lastInput < IDLE_AFTER_MS) pendingSeconds += TICK_MS / 1000;
      if (now - lastSent >= SEND_EVERY_MS) flush();
    }, TICK_MS);
    const onVisibility = () => {
      if (document.visibilityState === "hidden") flush();
    };
    for (const name of INPUT_EVENTS) window.addEventListener(name, onInput, { capture: true, passive: true });
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.clearInterval(tick);
      for (const name of INPUT_EVENTS) window.removeEventListener(name, onInput, { capture: true });
      document.removeEventListener("visibilitychange", onVisibility);
      flush();
    };
  }, [enabled]);
}
