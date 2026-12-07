/** Hosted mode's sign-in, kept in localStorage, and the per-tester names of the app's other
 * localStorage keys, so testers sharing a browser never see each other's drafts or counts. */

export interface Tester {
  id: number;
  label: string;
}

const TOKEN_KEY = "tagging.token";
const TESTER_KEY = "tagging.tester";

export function readToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function readTester(): Tester | null {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(TESTER_KEY) ?? "null");
    if (parsed && typeof parsed === "object") {
      const { id, label } = parsed as Record<string, unknown>;
      if (typeof id === "number" && typeof label === "string") return { id, label };
    }
  } catch {
    // Unreadable; treated as signed out.
  }
  return null;
}

export function saveSignIn(token: string, tester: Tester): void {
  try {
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(TESTER_KEY, JSON.stringify(tester));
  } catch {
    // Storage blocked; the sign-in won't survive a reload.
  }
}

export function clearSignIn(): void {
  try {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(TESTER_KEY);
  } catch {
    // Storage blocked; nothing to clear.
  }
}

/** `key` locally; with a tester signed in, `tagging.` becomes `tagging.t<id>.`. */
export function scopedKey(key: string): string {
  const tester = readTester();
  return tester ? key.replace(/^tagging\./, `tagging.t${tester.id}.`) : key;
}
