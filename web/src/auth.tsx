import { Workflow } from "lucide-react";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { api, ApiError, sessionExpired, setCsrfToken } from "./model";

export type OperatorSession = {
  id: string;
  username: string;
  roles: ("viewer" | "author" | "validator" | "operator" | "approver")[];
  csrf_token: string | null;
};

export function SessionGate({ children }: {
  children: (session: OperatorSession, signOut: () => Promise<void>) => ReactNode;
}) {
  const [session, setSession] = useState<OperatorSession | null>(null);
  const [checking, setChecking] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  function accept(value: OperatorSession | null) {
    setCsrfToken(value?.csrf_token ?? null);
    setSession(value);
  }

  useEffect(() => {
    let active = true;
    function expire() {
      accept(null);
      setError("Your session ended. Sign in again to continue.");
    }
    window.addEventListener(sessionExpired, expire);
    api<OperatorSession>("/auth/session")
      .then((value) => { if (active) accept(value); })
      .catch((failure: Error) => {
        if (active && !(failure instanceof ApiError && failure.status === 401)) {
          setError(failure.message);
        }
      })
      .finally(() => { if (active) setChecking(false); });
    return () => {
      active = false;
      window.removeEventListener(sessionExpired, expire);
    };
  }, []);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const token = String(new FormData(form).get("token")).trim();
    setSubmitting(true);
    setError("");
    try {
      accept(await api<OperatorSession>("/auth/login", "POST", { token }));
      form.reset();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  async function signOut() {
    try {
      await api<void>("/auth/logout", "POST");
    } catch (failure) {
      if (!(failure instanceof ApiError && failure.status === 401)) throw failure;
    }
    accept(null);
    setError("");
  }

  if (session) return children(session, signOut);
  return (
    <main className="sign-in">
      <section className="panel sign-in-card" aria-labelledby="sign-in-title">
        <span className="brand-icon"><Workflow size={20} /></span>
        <h1 id="sign-in-title">Sign in to ETL Workbench</h1>
        {checking ? <p role="status" className="muted">Checking your session…</p> : (
          <form onSubmit={(event) => void signIn(event)}>
            <label>Operator token
              <input name="token" type="password" autoComplete="off" required />
            </label>
            {error && <p className="error" role="alert">{error}</p>}
            <button className="button primary" disabled={submitting}>
              {submitting ? "Signing in…" : "Sign in"}
            </button>
          </form>
        )}
      </section>
    </main>
  );
}
