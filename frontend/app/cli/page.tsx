"use client";

/**
 * The browser half of `ember login`.
 *
 * A terminal can't receive a redirect, so it prints a short code and waits.
 * This page is where that code becomes a credential: the user confirms here,
 * in a browser they're already signed into, and the CLI's next poll collects
 * the key. Nothing secret is ever shown on this screen — the code identifies
 * the request, it isn't the credential.
 */

import { motion } from "framer-motion";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import {
  getCliAuthRequest,
  resolveCliAuthRequest,
  type CliAuthRequestInfo,
} from "@/lib/api";

type Outcome = "approved" | "denied";

function formatRequestedAt(iso: string | null): string | null {
  if (!iso) return null;
  const when = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
  if (Number.isNaN(when.getTime())) return null;
  const seconds = Math.round((Date.now() - when.getTime()) / 1000);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  return when.toLocaleString();
}

function CliAuthPanel() {
  const router = useRouter();
  const params = useSearchParams();

  // Pre-filled from the URL the CLI printed; typed by hand otherwise.
  const [code, setCode] = useState(params.get("code") ?? "");
  const [request, setRequest] = useState<CliAuthRequestInfo | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const lookUp = useCallback(async (value: string) => {
    setBusy(true);
    setError(null);
    try {
      setRequest(await getCliAuthRequest(value));
    } catch (e) {
      setRequest(null);
      setError(e instanceof Error ? e.message : "Couldn't look up that code.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    const fromUrl = params.get("code");
    if (fromUrl) void lookUp(fromUrl);
  }, [params, lookUp]);

  const resolve = async (approve: boolean) => {
    if (!request) return;
    setBusy(true);
    setError(null);
    try {
      await resolveCliAuthRequest(request.user_code, approve);
      setOutcome(approve ? "approved" : "denied");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't complete that.");
    } finally {
      setBusy(false);
    }
  };

  // --- Done -----------------------------------------------------------
  if (outcome) {
    return (
      <div className="text-center">
        <h1 className="font-display text-2xl font-medium tracking-tight text-foreground">
          {outcome === "approved" ? "Device connected" : "Request denied"}
        </h1>
        <p className="mt-3 text-sm text-muted">
          {outcome === "approved"
            ? "You can close this tab and go back to your terminal."
            : "Nothing was granted. If you didn't start this, no further action is needed."}
        </p>
        <button
          onClick={() => router.push("/settings")}
          className="mt-8 rounded-xl border border-border-soft bg-raised px-4 py-3 text-sm font-medium text-foreground transition-colors hover:bg-overlay"
        >
          Manage connected devices
        </button>
      </div>
    );
  }

  // --- Confirm --------------------------------------------------------
  if (request) {
    return (
      <div>
        <div className="text-center">
          <h1 className="font-display text-2xl font-medium tracking-tight text-foreground">
            Connect this device?
          </h1>
          <p className="mt-3 text-sm text-muted">
            Something is asking to sign in to your Ember account from a terminal.
            Only continue if you started this yourself.
          </p>
        </div>

        <dl className="mt-8 divide-y divide-border-soft rounded-xl border border-border-soft bg-raised">
          <div className="flex items-center justify-between gap-4 px-4 py-3">
            <dt className="text-sm text-muted">Code</dt>
            <dd className="font-mono text-sm tracking-[0.2em] text-foreground">
              {request.user_code}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-4 px-4 py-3">
            <dt className="text-sm text-muted">Asking</dt>
            {/* Client-supplied and never trusted, so it's shown as plain text. */}
            <dd className="truncate text-sm text-foreground">
              {request.label ?? "An unidentified client"}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-4 px-4 py-3">
            <dt className="text-sm text-muted">Requested</dt>
            <dd className="text-sm text-foreground">
              {formatRequestedAt(request.requested_at) ?? "moments ago"}
            </dd>
          </div>
        </dl>

        <p className="mt-4 text-xs text-muted">
          Approving gives this device full access to your account, including your
          memories and files it can reach, until you sign it out from Settings.
        </p>

        {error && (
          <p className="mt-4 rounded-xl border border-red-500/20 bg-red-500/10 p-3 text-center text-sm text-red-400">
            {error}
          </p>
        )}

        <div className="mt-6 flex gap-3">
          <button
            onClick={() => resolve(false)}
            disabled={busy}
            className="flex-1 rounded-xl border border-border-soft bg-raised px-4 py-3 text-sm font-medium text-foreground transition-colors hover:bg-overlay disabled:opacity-70"
          >
            Deny
          </button>
          <button
            onClick={() => resolve(true)}
            disabled={busy}
            className="flex-1 rounded-xl bg-ember-amber px-4 py-3 text-sm font-medium text-void transition-opacity hover:opacity-90 disabled:opacity-70"
          >
            {busy ? "Working..." : "Approve"}
          </button>
        </div>
      </div>
    );
  }

  // --- Enter a code ---------------------------------------------------
  return (
    <div>
      <div className="text-center">
        <h1 className="font-display text-2xl font-medium tracking-tight text-foreground">
          Connect a device
        </h1>
        <p className="mt-3 text-sm text-muted">
          Enter the code shown in your terminal.
        </p>
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void lookUp(code);
        }}
        className="mt-8 flex flex-col gap-4"
      >
        <input
          value={code}
          onChange={(e) => setCode(e.target.value)}
          autoFocus
          autoComplete="off"
          spellCheck={false}
          placeholder="XXXX-XXXX"
          aria-label="Device code"
          className="rounded-xl border border-border-soft bg-raised px-4 py-3 text-center font-mono text-lg tracking-[0.3em] text-foreground uppercase outline-none transition-colors focus:border-ember-amber focus:ring-1 focus:ring-ember-amber"
        />

        {error && (
          <p className="rounded-xl border border-red-500/20 bg-red-500/10 p-3 text-center text-sm text-red-400">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={busy || code.trim().length === 0}
          className="rounded-xl bg-ember-amber px-4 py-3 text-sm font-medium text-void transition-opacity hover:opacity-90 disabled:opacity-70"
        >
          {busy ? "Checking..." : "Continue"}
        </button>
      </form>

      <p className="mt-8 text-center text-sm text-muted">
        Didn&apos;t start this?{" "}
        <Link href="/settings" className="font-medium text-ember-amber hover:underline">
          Review your devices
        </Link>
      </p>
    </div>
  );
}

export default function CliAuthPage() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4">
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.6, ease: [0.16, 1, 0.3, 1] }}
        className="w-full max-w-md rounded-[2rem] border border-border-soft bg-surface p-8 sm:p-10"
      >
        <div className="mb-8 flex justify-center">
          <span className="relative grid h-10 w-10 place-items-center">
            <span className="absolute h-3 w-3 rounded-full bg-ember-amber" />
            <span className="absolute h-10 w-10 rounded-full border border-ember-amber/25" />
          </span>
        </div>
        {/* useSearchParams needs a boundary for the static shell to prerender. */}
        <Suspense fallback={<p className="text-center text-sm text-muted">Loading...</p>}>
          <CliAuthPanel />
        </Suspense>
      </motion.div>
    </div>
  );
}
