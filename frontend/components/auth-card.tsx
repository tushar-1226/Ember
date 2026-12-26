"use client";

import Link from "next/link";
import { InlineError } from "@/components/feedback";

/** The centred card the signed-out pages (forgot and reset password) share. */
export function AuthCard({ title, subtitle, children }: { title: string; subtitle?: string; children: React.ReactNode }) {
  return (
    <div className="relative flex min-h-screen items-center justify-center bg-background px-4">
      <div className="relative z-10 w-full max-w-lg rounded-[2rem] border border-border-soft bg-surface p-10 sm:p-14">
        <div className="mb-8 text-center">
          <Link href="/" className="inline-block group" aria-label="Ember home">
            <span className="relative grid h-10 w-10 place-items-center">
              <span className="absolute h-3 w-3 rounded-full bg-ember-amber" />
              <span className="absolute h-10 w-10 rounded-full border border-ember-amber/25 transition-transform group-hover:scale-110" />
            </span>
          </Link>
          <h1 className="mt-6 font-display text-3xl font-medium tracking-tight text-foreground">{title}</h1>
          {subtitle && <p className="mt-2 text-sm text-muted">{subtitle}</p>}
        </div>
        {children}
      </div>
    </div>
  );
}

export const authInput =
  "rounded-xl border border-border-soft bg-raised px-4 py-3 text-foreground outline-none transition-colors focus:border-ember-amber focus:ring-1 focus:ring-ember-amber";

export const authButton =
  "mt-2 rounded-xl bg-ember-amber px-4 py-3 text-sm font-medium text-void transition-opacity hover:opacity-90 disabled:opacity-70";

/** A sign-in form's error, in Ember's inline style. */
export function AuthError({ children }: { children: React.ReactNode }) {
  return <InlineError className="mb-6">{children}</InlineError>;
}
