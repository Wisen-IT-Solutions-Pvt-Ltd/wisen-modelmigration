import { type FormEvent, useState } from "react";
import { api } from "../api";
import { ErrorBox } from "../components/ui";

export function Login({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.login(email, password);
      setPassword("");
      onLoggedIn();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page login" id="main">
      <h1>Model Migration</h1>
      <p className="muted">Test your model migration before your users do.</p>
      <form onSubmit={submit} className="card" aria-label="Sign in">
        <label>E-mail<input type="email" autoComplete="username" required value={email}
                             onChange={(e) => setEmail(e.target.value)} /></label>
        <label>Password<input type="password" autoComplete="current-password" required value={password}
                               onChange={(e) => setPassword(e.target.value)} /></label>
        <ErrorBox error={error} />
        <button type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
      </form>
    </main>
  );
}
