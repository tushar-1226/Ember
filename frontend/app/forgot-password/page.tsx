"use client";

/**
 * Ask for a password reset link. The page says the same thing whether or not
 * the address has an account, so it can't be used to find out who does.
 */

import Link from "next/link";
import { useState } from "react";
import { AuthCard, AuthError, authButton, authInput } from "@/components/auth-card";
import { requestPasswordReset } from "@/lib/api";
import { humanize } from "@/lib/errors";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await requestPasswordReset(email.trim());
      setSentTo(email.trim());
    } catch (err) {
      setError(humanize(err, "Something went wrong. Try again."));
    } finally {
      setBusy(false);
    }
  }

  if (sentTo) {
    return (
      <AuthCard title="Check your email">
        <div className="space-y-4 text-center text-sm leading-relaxed text-muted">
          <p>
            If there&apos;s an Ember account for <span className="text-foreground">{sentTo}</span>, a link to choose a
            new password is on its way. It works for 30 minutes.
          </p>
          <p>Nothing after a few minutes? Check spam, or make sure it&apos;s the address you signed up with.</p>
        </div>
        <div className="mt-8 flex flex-col items-center gap-3 text-sm">
          <button type="button" onClick={() => setSentTo(null)} className="text-muted transition-colors hover:text-ember-amber">
            Use a different email
          </button>
          <Link href="/login" className="font-medium text-ember-amber hover:underline">
            Back to sign in
          </Link>
        </div>
      </AuthCard>
    );
  }

  return (
    <AuthCard title="Forgot your password?" subtitle="Enter your email and Ember will send a link to choose a new one.">
      {error && <AuthError>{error}</AuthError>}
      <form onSubmit={submit} className="flex flex-col gap-5">
        <div className="flex flex-col gap-2">
          <label htmlFor="email" className="text-sm font-medium text-foreground">
            Email
          </label>
          <input
            id="email"
            type="email"
            required
            autoFocus
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className={authInput}
            placeholder="you@example.com"
          />
        </div>
        <button type="submit" disabled={busy || !email.trim()} className={authButton}>
          {busy ? "Sending…" : "Send reset link"}
        </button>
      </form>
      <p className="mt-8 text-center text-sm text-muted">
        Remembered it?{" "}
        <Link href="/login" className="font-medium text-ember-amber hover:underline">
          Sign in
        </Link>
      </p>
    </AuthCard>
  );
}
