"use client";

import { motion, useMotionValue, useTransform } from "framer-motion";
import Link from "next/link";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { GoogleSignIn } from "@/components/google-sign-in";
import { AuthError } from "@/components/auth-card";
import { OFFLINE_MESSAGE, humanize } from "@/lib/errors";

/** What went wrong, from the codes Auth.js puts on the URL or returns. */
function signInMessage(error: string | null | undefined, code?: string | null): string {
  if (code === "rate_limited") return "Too many wrong passwords for this account. Try again in a few minutes.";
  if (code === "unreachable") return OFFLINE_MESSAGE;
  if (error === "AccessDenied") return "Google didn't confirm that email address, so it can't sign in here.";
  if (error === "CredentialsSignin") return "Invalid email or password. Please try again.";
  return "Couldn't sign you in. Please try again.";
}

/**
 * Where to land after signing in. Middleware sets callbackUrl when it bounces
 * someone off a protected route, and /cli in particular carries a device code
 * in its query string that has to survive the round trip.
 *
 * Read at submit time from window.location rather than useSearchParams, which
 * would need a Suspense boundary around this whole form. Only same-origin paths
 * are honored — a callbackUrl is attacker-supplied, and an absolute URL here
 * would turn the login page into an open redirect.
 */
function safeCallbackUrl(): string {
  if (typeof window === "undefined") return "/today";
  const raw = new URLSearchParams(window.location.search).get("callbackUrl");
  if (!raw) return "/today";
  if (!raw.startsWith("/") || raw.startsWith("//")) return "/today";
  return raw;
}

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // A Google sign-in that failed comes back here with ?error=.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const err = params.get("error");
    // Read after mount: the server render has no URL to read it from.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (err) setError(signInMessage(err, params.get("code")));
  }, []);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsLoading(true);
    setError(null);
    try {
      const { signIn } = await import("next-auth/react");
      const res = await signIn("credentials", {
        email,
        password,
        redirect: false
      });
      
      if (res?.error) {
        setError(signInMessage(res.error, res.code));
        setIsLoading(false);
      } else {
        router.push(safeCallbackUrl());
      }
    } catch (err) {
      setError(humanize(err, "Couldn't sign you in. Please try again."));
      setIsLoading(false);
    }
  };

  const mouseX = useMotionValue(0);
  const mouseY = useMotionValue(0);

  const handleMouseMove = (e: React.MouseEvent) => {
    const { clientX, clientY } = e;
    const { innerWidth, innerHeight } = window;
    const x = (clientX / innerWidth - 0.5) * 2;
    const y = (clientY / innerHeight - 0.5) * 2;
    mouseX.set(x);
    mouseY.set(y);
  };

  const rotateX = useTransform(mouseY, [-1, 1], [8, -8]);
  const rotateY = useTransform(mouseX, [-1, 1], [-8, 8]);

  return (
    <div
      className="relative flex min-h-screen items-center justify-center bg-background px-4 overflow-hidden"
      onMouseMove={handleMouseMove}
    >
      <motion.div
        style={{ rotateX, rotateY, transformStyle: "preserve-3d" }}
        className="relative z-10 w-full max-w-lg perspective-1000"
      >
        <motion.div
          initial={{ opacity: 0, scale: 0.95, y: 20 }}
          animate={{ opacity: 1, scale: 1, y: 0 }}
          transition={{ duration: 1, ease: [0.16, 1, 0.3, 1] }}
          className="w-full rounded-[2rem] border border-border-soft bg-surface p-10 sm:p-14"
        >
        <div className="mb-8 text-center">
          <Link href="/" className="inline-block group" data-cursor="hot">
            <span className="relative grid h-10 w-10 place-items-center">
              <span className="absolute h-3 w-3 rounded-full bg-ember-amber" />
              <span className="absolute h-10 w-10 rounded-full border border-ember-amber/25 transition-transform group-hover:scale-110" />
            </span>
          </Link>
          <h1 className="mt-6 font-display text-3xl font-medium tracking-tight text-foreground">
            Welcome Back
          </h1>
          <p className="mt-2 text-sm text-muted">
            Sign in to continue to Ember.
          </p>
        </div>

        {error && (
          <motion.div initial={{ opacity: 0, y: -10 }} animate={{ opacity: 1, y: 0 }}>
            <AuthError>{error}</AuthError>
          </motion.div>
        )}

        <form onSubmit={handleLogin} className="flex flex-col gap-5">
          <div className="flex flex-col gap-2">
            <label className="text-sm font-medium text-foreground">Email</label>
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="rounded-xl border border-border-soft bg-raised px-4 py-3 text-foreground outline-none transition-colors focus:border-ember-amber focus:ring-1 focus:ring-ember-amber"
              placeholder="you@example.com"
            />
          </div>

          <div className="flex flex-col gap-2">
            <div className="flex items-center justify-between">
              <label className="text-sm font-medium text-foreground">Password</label>
              <Link href="/forgot-password" className="text-xs text-muted hover:text-ember-amber transition-colors">
                Forgot password?
              </Link>
            </div>
            <input
              type="password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="rounded-xl border border-border-soft bg-raised px-4 py-3 text-foreground outline-none transition-colors focus:border-ember-amber focus:ring-1 focus:ring-ember-amber"
              placeholder="••••••••"
            />
          </div>

          <button
            type="submit"
            disabled={isLoading}
            className="mt-2 rounded-xl bg-ember-amber px-4 py-3 text-sm font-medium text-void transition-opacity hover:opacity-90 disabled:opacity-70"
          >
            {isLoading ? (
              <span className="flex items-center justify-center gap-2">
                <div className="h-4 w-4 animate-spin rounded-full border-2 border-void/30 border-t-void" />
                Signing in...
              </span>
            ) : (
              <span>Sign In</span>
            )}
          </button>
        </form>

        <GoogleSignIn callbackUrl={safeCallbackUrl} />

        <p className="mt-8 text-center text-sm text-muted">
          Don't have an account?{" "}
          <Link href="/signup" className="font-medium text-ember-amber hover:underline">
            Sign up
          </Link>
        </p>
        </motion.div>
      </motion.div>
    </div>
  );
}
