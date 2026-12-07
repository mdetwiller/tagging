/** The highlights judged for a code since its last "Check for drift", kept per code in
 * localStorage so the count survives leaving the code and reloading the page. Only "Check for
 * drift" clears it. */

import { scopedKey } from "./storage";

const key = (codeId: number) => scopedKey(`tagging.session.${codeId}`);

export function sessionIds(codeId: number): Set<number> {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(key(codeId)) ?? "[]");
    return new Set(Array.isArray(parsed) ? parsed.filter((x): x is number => typeof x === "number") : []);
  } catch {
    return new Set();
  }
}

export function addToSession(codeId: number, hid: number): void {
  const ids = sessionIds(codeId);
  if (ids.has(hid)) return;
  ids.add(hid);
  localStorage.setItem(key(codeId), JSON.stringify([...ids]));
}

export function clearSession(codeId: number): void {
  localStorage.removeItem(key(codeId));
}
