import { useState, type FormEvent } from "react";
import { api, errorDetail } from "../lib/api";
import { saveSignIn, type Tester } from "../lib/storage";

interface Props {
  onSignedIn: (tester: Tester) => void;
}

/** Hosted mode's sign-in: one access code opens that tester's workspace. */
export default function AccessCode({ onSignedIn }: Props) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!code.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      const { token, tester } = await api.login(code.trim());
      saveSignIn(token, tester);
      onSignedIn(tester);
    } catch (err) {
      setError(errorDetail(err));
      setBusy(false);
    }
  };

  return (
    <div className="access-code">
      <form className="access-code-form" onSubmit={submit}>
        <h1>Tagging</h1>
        <label htmlFor="access-code-input">Access code</label>
        <input
          id="access-code-input"
          value={code}
          onChange={(e) => setCode(e.target.value)}
          autoComplete="off"
          autoFocus
        />
        <button type="submit" className="btn-primary" disabled={busy || !code.trim()}>
          Open
        </button>
        {error && <p className="error">{error}</p>}
      </form>
    </div>
  );
}
