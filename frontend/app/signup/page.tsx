"use client";

import { motion, useMotionValue, useTransform } from "framer-motion";
import Link from "next/link";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { registerAccount } from "@/lib/api";
import { GoogleSignIn } from "@/components/google-sign-in";

export default function SignupPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSignup = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    setIsLoading(true);
    try {
      await registerAccount(email, password);
      const { signIn } = await import("next-auth/react");
      const res = await signIn("credentials", { email, password, redirect: false });
      if (res?.error) {
        setError("Account created, but sign-in failed. Please try logging in.");
        setIsLoading(false);
        return;
      }
      router.push("/welcome");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create account.");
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
      className="relative flex min-h-screen items-center justify-center bg-background px-4 py-12 overflow-hidden"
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
            Join Ember
          </h1>
          <p className="mt-2 text-sm text-muted">
            Start remembering what matters.
          </p>
        </div>

        {error && (
          <motion.div
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            className="mb-6 rounded-xl border border-red-500/20 bg-red-500/10 p-4 text-sm text-red-400 text-center"
          >
            {error}
          </motion.div>
        )}

        <form onSubmit={handleSignup} className="flex flex-col gap-5">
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
            <label className="text-sm font-medium text-foreground">Password</label>
            <input
              type="password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="rounded-xl border border-border-soft bg-raised px-4 py-3 text-foreground outline-none transition-colors focus:border-ember-amber focus:ring-1 focus:ring-ember-amber"
              placeholder="••••••••"
            />
          </div>

          <div className="flex flex-col gap-2">
            <label className="text-sm font-medium text-foreground">Confirm Password</label>
            <input
              type="password"
              required
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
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
                Creating account...
              </span>
            ) : (
              <span>Sign Up</span>
            )}
          </button>
        </form>

        <GoogleSignIn callbackUrl={() => "/welcome"} />

        <p className="mt-8 text-center text-sm text-muted">
          Already have an account?{" "}
          <Link href="/login" className="font-medium text-ember-amber hover:underline">
            Sign in
          </Link>
        </p>
        </motion.div>
      </motion.div>
    </div>
  );
}
