"use client";

/**
 * How Ember tells you things: a short toast in the corner, a confirm dialog in
 * place of the browser's own, and an inline note for a form that failed.
 *
 * `toast()` and `confirmAction()` work from anywhere (an event handler, a
 * catch block) without a hook: they talk to the one <FeedbackHost /> mounted
 * in the root layout.
 */

import { AnimatePresence, motion } from "framer-motion";
import Link from "next/link";
import { useEffect, useRef, useSyncExternalStore } from "react";
import { humanize } from "@/lib/errors";

// ---------------------------------------------------------------------------
// Store
// ---------------------------------------------------------------------------
export type ToastTone = "done" | "error" | "info";

type ToastOptions = {
  tone?: ToastTone;
  title?: string;
  /** A page of Ember to open when the toast is clicked. */
  href?: string;
  /** How long it stays, in ms. */
  duration?: number;
};

type Toast = { id: number; tone: ToastTone; title?: string; text: string; href?: string; duration: number };

export type ConfirmOptions = {
  title: string;
  body?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  /** For something that can't be undone: Cancel takes the focus, not the action. */
  danger?: boolean;
};

type PendingConfirm = ConfirmOptions & { id: number; resolve: (ok: boolean) => void };

type State = { toasts: Toast[]; confirm: PendingConfirm | null };

let state: State = { toasts: [], confirm: null };
const listeners = new Set<() => void>();
let nextId = 1;
const EMPTY: State = { toasts: [], confirm: null };

function set(next: State) {
  state = next;
  listeners.forEach((l) => l());
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => listeners.delete(l);
}

const MAX_TOASTS = 3;

function dismissToast(id: number) {
  set({ ...state, toasts: state.toasts.filter((t) => t.id !== id) });
}

/** Show a short message in the corner. It leaves on its own. */
export function toast(text: string, opts: ToastOptions = {}) {
  const tone = opts.tone ?? "info";
  const href = opts.href && opts.href.startsWith("/") && !opts.href.startsWith("//") ? opts.href : undefined;
  const duration = opts.duration ?? (tone === "error" ? 8000 : 4500);
  const t: Toast = { id: nextId++, tone, title: opts.title, text, href, duration };
  set({ ...state, toasts: [...state.toasts, t].slice(-MAX_TOASTS) });
  return t.id;
}

/** Show what went wrong, in words for people, whatever the catch block got. */
export function toastError(e: unknown, fallback?: string) {
  return toast(humanize(e, fallback), { tone: "error" });
}

/** Ember's own confirm dialog. Resolves true when the person goes ahead. */
export function confirmAction(opts: ConfirmOptions): Promise<boolean> {
  return new Promise((resolve) => {
    state.confirm?.resolve(false); // a newer question replaces an open one
    set({ ...state, confirm: { ...opts, id: nextId++, resolve } });
  });
}

function answer(ok: boolean) {
  const c = state.confirm;
  if (!c) return;
  set({ ...state, confirm: null });
  c.resolve(ok);
}

// ---------------------------------------------------------------------------
// Pieces
// ---------------------------------------------------------------------------
function Dot({ tone }: { tone: ToastTone }) {
  if (tone === "error") {
    return <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full border border-foreground" aria-hidden />;
  }
  return (
    <span
      className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${tone === "done" ? "bg-accent" : "bg-muted"}`}
      aria-hidden
    />
  );
}

function ToastCard({ t }: { t: Toast }) {
  useEffect(() => {
    const timer = setTimeout(() => dismissToast(t.id), t.duration);
    return () => clearTimeout(timer);
  }, [t.id, t.duration]);

  const words = (
    <>
      {t.title && <p className="text-[13px] font-medium text-foreground">{t.title}</p>}
      <p className={`text-[13px] leading-snug ${t.title ? "mt-0.5 text-muted" : "text-foreground"}`}>{t.text}</p>
    </>
  );

  return (
    <motion.div
      layout
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 8, transition: { duration: 0.15 } }}
      transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
      role={t.tone === "error" ? "alert" : "status"}
      className="pointer-events-auto flex w-80 max-w-[calc(100vw-2.5rem)] gap-3 rounded-xl border border-border bg-surface px-4 py-3 shadow-lg"
    >
      <Dot tone={t.tone} />
      {t.href ? (
        <Link href={t.href} onClick={() => dismissToast(t.id)} className="min-w-0 flex-1">
          {words}
        </Link>
      ) : (
        <div className="min-w-0 flex-1">{words}</div>
      )}
      <button
        type="button"
        onClick={() => dismissToast(t.id)}
        aria-label="Dismiss"
        className="self-start font-mono text-[10px] uppercase tracking-widest text-faint hover:text-foreground"
      >
        close
      </button>
    </motion.div>
  );
}

function ConfirmDialog({ c }: { c: PendingConfirm }) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  const okRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const back = document.activeElement as HTMLElement | null;
    (c.danger ? cancelRef : okRef).current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        answer(false);
      } else if (e.key === "Tab") {
        // Keep focus on the two buttons while the dialog is open.
        const order = [cancelRef.current, okRef.current].filter(Boolean) as HTMLElement[];
        const i = order.indexOf(document.activeElement as HTMLElement);
        e.preventDefault();
        order[(i + (e.shiftKey ? -1 : 1) + order.length) % order.length]?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      back?.focus?.();
    };
  }, [c.id, c.danger]);

  return (
    <motion.div
      className="fixed inset-0 z-[80] flex items-center justify-center p-5"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0, transition: { duration: 0.12 } }}
    >
      <div className="absolute inset-0 bg-void/70 backdrop-blur-[2px]" onClick={() => answer(false)} aria-hidden />
      <motion.div
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={`confirm-title-${c.id}`}
        aria-describedby={c.body ? `confirm-body-${c.id}` : undefined}
        initial={{ opacity: 0, y: 10, scale: 0.98 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        exit={{ opacity: 0, y: 6, scale: 0.98, transition: { duration: 0.12 } }}
        transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
        className="relative w-full max-w-sm rounded-2xl border border-border bg-surface p-6 shadow-2xl"
      >
        <h2 id={`confirm-title-${c.id}`} className="font-display text-lg font-medium tracking-tight text-foreground">
          {c.title}
        </h2>
        {c.body && (
          <p id={`confirm-body-${c.id}`} className="mt-2 text-sm leading-relaxed text-muted">
            {c.body}
          </p>
        )}
        <div className="mt-6 flex justify-end gap-2">
          <button
            ref={cancelRef}
            type="button"
            onClick={() => answer(false)}
            className="rounded-lg border border-border px-4 py-2 text-sm text-muted transition-colors hover:bg-raised hover:text-foreground focus-visible:outline focus-visible:outline-1 focus-visible:outline-offset-2 focus-visible:outline-foreground"
          >
            {c.cancelLabel ?? "Cancel"}
          </button>
          <button
            ref={okRef}
            type="button"
            onClick={() => answer(true)}
            className="rounded-lg bg-foreground px-4 py-2 text-sm font-medium text-void transition-opacity hover:opacity-90 focus-visible:outline focus-visible:outline-1 focus-visible:outline-offset-2 focus-visible:outline-foreground"
          >
            {c.confirmLabel ?? "Continue"}
          </button>
        </div>
      </motion.div>
    </motion.div>
  );
}

/** Mounted once, in the root layout. */
export function FeedbackHost() {
  const s = useSyncExternalStore(subscribe, () => state, () => EMPTY);
  return (
    <>
      <div
        aria-live="polite"
        className="pointer-events-none fixed bottom-5 left-1/2 z-[70] flex -translate-x-1/2 flex-col items-center gap-2 sm:left-auto sm:right-5 sm:translate-x-0 sm:items-end"
      >
        <AnimatePresence initial={false}>
          {s.toasts.map((t) => (
            <ToastCard key={t.id} t={t} />
          ))}
        </AnimatePresence>
      </div>
      <AnimatePresence>{s.confirm && <ConfirmDialog key={s.confirm.id} c={s.confirm} />}</AnimatePresence>
    </>
  );
}

/** A form's own error, shown inline above or below it. */
export function InlineError({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return (
    <div
      role="alert"
      className={`flex items-start gap-2.5 rounded-xl border border-border bg-surface px-4 py-3 text-left text-sm leading-snug text-foreground ${className}`}
    >
      <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full border border-foreground" aria-hidden />
      <span className="min-w-0 flex-1">{children}</span>
    </div>
  );
}
