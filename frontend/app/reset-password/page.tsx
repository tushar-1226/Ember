"use client";

/**
 * Choose a new password, from the emailed link. The token arrives in the URL
 * fragment (#token=...), which no server sees; it's read once and wiped from
 * the address bar so it doesn't linger in history or get shared by accident.
 */

import Link from "next/link";
import { useEffect, useState } from "react";
import { AuthCard, AuthError, authButton, authInput } from "@/components/auth-card";
import { checkPasswordReset, resetPassword } from "@/lib/api";
import { humanize } from "@/lib/errors";

type State = "checking" | "invalid" | "ready" | "done";

export default function ResetPasswordPage() {
  const [token, setToken] = useState<string | null>(null);
  const [state, setState] = useState<State>("checking");
  const [email, setEmail] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // Read on load, and again if another link is opened in this same tab
    // (only the fragment changes, so the page doesn't reload).
    const read = (first: boolean) => {
      const t = new URLSearchParams(window.location.hash.slice(1)).get("token");
      window.history.replaceState(null, "", window.location.pathname);
      if (!t) {
        if (first) Promise.resolve().then(() => setState("invalid"));
        return;
      }
      setState("checking");
      setError(null);
      setPassword("");
      setConfirm("");
      checkPasswordReset(t)
        .then((r) => {
          setToken(t);
          setEmail(r.email ?? null);
          setState(r.valid ? "ready" : "invalid");
        })
        .catch(() => {
          setToken(t);
          setState("ready"); // can't check right now; the submit will say if it's stale
        });
    };
    Promise.resolve().then(() => read(true));
    const onHash = () => read(false);
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!token) return;
    if (password.length < 8) {
      setError("Use at least 8 characters.");
      return;
    }
    if (password !== confirm) {
      setError("The two passwords don't match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await resetPassword(token, password);
      setState("done");
    } catch (err) {
      const msg = humanize(err, "Something went wrong. Try again.");
      if (/expired|already used/i.test(msg)) setState("invalid");
      else setError(msg);
    } finally {
      setBusy(false);
    }
  }

  if (state === "checking") {
    return (
      <AuthCard title="Choose a new password">
        <p className="text-center text-sm text-muted">Checking your link…</p>
      </AuthCard>
    );
  }

  if (state === "invalid") {
    return (
      <AuthCard title="This link doesn't work">
        <p className="text-center text-sm leading-relaxed text-muted">
          Reset links work once, for 30 minutes, and only the newest one you asked for. Ask for a new one.
        </p>
        <div className="mt-8 flex flex-col items-center gap-3 text-sm">
          <Link href="/forgot-password" className="font-medium text-ember-amber hover:underline">
            Send a new link
          </Link>
          <Link href="/login" className="text-muted transition-colors hover:text-ember-amber">
            Back to sign in
          </Link>
        </div>
      </AuthCard>
    );
  }

  if (state === "done") {
    return (
      <AuthCard title="Password changed">
        <p className="text-center text-sm leading-relaxed text-muted">
          You can sign in with your new password. Any other devices that were signed in have been signed out.
        </p>
        <div className="mt-8 text-center">
          <Link href="/login" className={`${authButton} inline-block px-8`}>
            Sign in
          </Link>
        </div>
      </AuthCard>
    );
  }

  return (
    <AuthCard title="Choose a new password" subtitle={email ? `For ${email}` : undefined}>
      {error && <AuthError>{error}</AuthError>}
      <form onSubmit={submit} className="flex flex-col gap-5">
        <div className="flex flex-col gap-2">
          <label htmlFor="password" className="text-sm font-medium text-foreground">
            New password
          </label>
          <input
            id="password"
            type="password"
            required
            autoFocus
            autoComplete="new-password"
            minLength={8}
            maxLength={256}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className={authInput}
            placeholder="At least 8 characters"
          />
        </div>
        <div className="flex flex-col gap-2">
          <label htmlFor="confirm" className="text-sm font-medium text-foreground">
            Type it again
          </label>
          <input
            id="confirm"
            type="password"
            required
            autoComplete="new-password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            className={authInput}
          />
        </div>
        <button type="submit" disabled={busy} className={authButton}>
          {busy ? "Saving…" : "Change password"}
        </button>
      </form>
    </AuthCard>
  );
}
