"use client";

/**
 * One commitment with its actions: done, snooze, remind, edit, drop (or reopen, once
 * closed). Used by the Commitments page and the daily brief.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { resolveLoop, updateLoop, type OpenLoop } from "@/lib/api";
import { dueLabel, duePresets, endOfLocalDay, notifyLoopsChanged, reminderLabel, remindPresets } from "@/lib/commitments";

function toDateInput(d: Date) {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function toDateTimeInput(d: Date) {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${toDateInput(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** Close a popup menu on a click outside it or on Escape. */
function useDismiss(open: boolean, ref: React.RefObject<HTMLDivElement | null>, close: () => void) {
  useEffect(() => {
    if (!open) return;
    function onDown(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) close();
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") close();
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, ref, close]);
}

export function CommitmentRow({
  loop,
  onUpdated,
  onRemoved,
  showSource = true,
}: {
  loop: OpenLoop;
  /** The loop changed but stays in this list (rescheduled, reworded, reopened). */
  onUpdated: (loop: OpenLoop) => void;
  /** The loop left this list (done, dropped). */
  onRemoved: (id: string) => void;
  showSource?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [snoozeOpen, setSnoozeOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(loop.description);
  const [error, setError] = useState<string | null>(null);
  const [remindOpen, setRemindOpen] = useState(false);
  const [remindAt, setRemindAt] = useState("");
  const menuRef = useRef<HTMLDivElement>(null);
  const remindRef = useRef<HTMLDivElement>(null);
  const closed = loop.status !== "open";
  const overdue = !closed && loop.overdue;
  const pendingReminder = closed ? null : reminderLabel(loop);

  useDismiss(snoozeOpen, menuRef, useCallback(() => setSnoozeOpen(false), []));
  useDismiss(remindOpen, remindRef, useCallback(() => setRemindOpen(false), []));

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      notifyLoopsChanged();
    } catch {
      setError("Couldn't save that. Try again.");
    } finally {
      setBusy(false);
    }
  }

  const close = (status: "done" | "dropped") =>
    run(async () => {
      await resolveLoop(loop.id, status);
      onRemoved(loop.id);
    });

  const reschedule = (date: Date | null) =>
    run(async () => {
      setSnoozeOpen(false);
      onUpdated(await updateLoop(loop.id, date ? { due_at: date.toISOString() } : { clear_due: true }));
    });

  const remind = (date: Date | null) =>
    run(async () => {
      setRemindOpen(false);
      onUpdated(await updateLoop(loop.id, date ? { remind_at: date.toISOString() } : { clear_remind: true }));
    });

  const saveText = () =>
    run(async () => {
      const t = text.trim();
      if (!t || t === loop.description) {
        setEditing(false);
        return;
      }
      onUpdated(await updateLoop(loop.id, { description: t }));
      setEditing(false);
    });

  const reopen = () =>
    run(async () => {
      await updateLoop(loop.id, { reopen: true });
      onRemoved(loop.id);
    });

  const action =
    "font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground focus-visible:text-foreground focus-visible:outline-none disabled:opacity-40";

  return (
    <li className="flex flex-col gap-2 rounded-xl border border-border-soft bg-surface px-4 py-3 sm:flex-row sm:items-start">
      {!closed && (
        <button
          type="button"
          disabled={busy}
          onClick={() => close("done")}
          aria-label={`Mark done: ${loop.description}`}
          title="Mark done"
          className="mt-0.5 hidden h-4 w-4 shrink-0 rounded-full border border-border transition-colors hover:border-foreground disabled:opacity-40 sm:block"
        />
      )}

      <div className="min-w-0 flex-1">
        {editing ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              saveText();
            }}
            className="flex gap-2"
          >
            <input
              autoFocus
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setEditing(false)}
              aria-label="Commitment"
              className="w-full rounded-lg border border-border-soft bg-void px-3 py-1.5 text-[14px] text-foreground focus:outline-none focus:ring-1 focus:ring-foreground/30"
            />
            <button type="submit" disabled={busy} className={action}>
              save
            </button>
          </form>
        ) : (
          <p className={`text-[14px] leading-snug ${closed ? "text-muted" : "text-foreground"}`}>{loop.description}</p>
        )}
        <p className="mt-1 flex flex-wrap items-center gap-x-2 font-mono text-[11px] text-faint">
          {closed ? (
            <span>
              {loop.status === "done" ? "done" : "dropped"}
              {loop.resolved_at ? ` ${new Date(loop.resolved_at).toLocaleDateString(undefined, { day: "numeric", month: "short" })}` : ""}
            </span>
          ) : (
            <span className={overdue ? "text-foreground" : ""}>
              {overdue && <span className="mr-1.5 inline-block h-1.5 w-1.5 rounded-full bg-accent align-middle" aria-hidden />}
              {dueLabel(loop)}
            </span>
          )}
          {pendingReminder && <span>{pendingReminder}</span>}
          {showSource && loop.session_id && (
            <Link
              href={`/reflect?chat=${encodeURIComponent(loop.session_id)}`}
              className="underline-offset-4 hover:text-muted hover:underline"
            >
              said in chat
            </Link>
          )}
        </p>
        {error && <p className="mt-1 text-[12px] text-muted">{error}</p>}
      </div>

      <div className="flex shrink-0 flex-wrap items-center gap-3 sm:pt-0.5">
        {closed ? (
          <button type="button" disabled={busy} onClick={reopen} className={action}>
            reopen
          </button>
        ) : (
          <>
            <button type="button" disabled={busy} onClick={() => close("done")} className={`${action} sm:hidden`}>
              done
            </button>
            <div ref={menuRef} className="relative">
              <button
                type="button"
                disabled={busy}
                onClick={() => setSnoozeOpen((v) => !v)}
                aria-expanded={snoozeOpen}
                aria-haspopup="menu"
                className={action}
              >
                {loop.due_at ? "snooze" : "set date"}
              </button>
              {snoozeOpen && (
                <div
                  role="menu"
                  className="absolute right-0 top-full z-20 mt-2 w-52 rounded-xl border border-border bg-overlay p-1.5"
                >
                  {duePresets().map((p) => (
                    <button
                      key={p.label}
                      type="button"
                      role="menuitem"
                      onClick={() => reschedule(p.date)}
                      className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-[13px] text-muted hover:bg-raised hover:text-foreground"
                    >
                      {p.label}
                      <span className="font-mono text-[10px] text-faint">
                        {p.date.toLocaleDateString(undefined, { weekday: "short", day: "numeric" })}
                      </span>
                    </button>
                  ))}
                  <label className="mt-1 flex items-center justify-between gap-2 border-t border-border-soft px-2.5 pt-2 text-[12px] text-faint">
                    Pick a date
                    <input
                      type="date"
                      min={toDateInput(new Date())}
                      onChange={(e) => {
                        if (!e.target.value) return;
                        const [y, m, d] = e.target.value.split("-").map(Number);
                        reschedule(endOfLocalDay(new Date(y, m - 1, d)));
                      }}
                      className="rounded border border-border-soft bg-void px-1.5 py-0.5 font-mono text-[11px] text-foreground"
                    />
                  </label>
                  {loop.due_at && (
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => reschedule(null)}
                      className="mt-1 w-full rounded-lg px-2.5 py-1.5 text-left text-[12px] text-faint hover:bg-raised hover:text-foreground"
                    >
                      Remove date
                    </button>
                  )}
                </div>
              )}
            </div>
            <div ref={remindRef} className="relative">
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  setRemindAt(toDateTimeInput(new Date(Date.now() + 3_600_000)));
                  setRemindOpen((v) => !v);
                }}
                aria-expanded={remindOpen}
                aria-haspopup="menu"
                className={action}
              >
                remind
              </button>
              {remindOpen && (
                <div
                  role="menu"
                  className="absolute right-0 top-full z-20 mt-2 w-60 rounded-xl border border-border bg-overlay p-1.5"
                >
                  {remindPresets(loop).map((p) => (
                    <button
                      key={p.label}
                      type="button"
                      role="menuitem"
                      onClick={() => remind(p.date)}
                      className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-[13px] text-muted hover:bg-raised hover:text-foreground"
                    >
                      {p.label}
                      <span className="font-mono text-[10px] text-faint">
                        {p.date.toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" })}
                      </span>
                    </button>
                  ))}
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      const when = new Date(remindAt);
                      if (Number.isNaN(when.getTime()) || when.getTime() < Date.now()) {
                        setError("Pick a time in the future.");
                        return;
                      }
                      remind(when);
                    }}
                    className="mt-1 flex items-center gap-2 border-t border-border-soft px-2.5 pt-2"
                  >
                    <input
                      type="datetime-local"
                      value={remindAt}
                      min={toDateTimeInput(new Date())}
                      onChange={(e) => setRemindAt(e.target.value)}
                      aria-label="Reminder time"
                      className="min-w-0 flex-1 rounded border border-border-soft bg-void px-1.5 py-0.5 font-mono text-[11px] text-foreground"
                    />
                    <button type="submit" className={action}>
                      set
                    </button>
                  </form>
                  {pendingReminder && (
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => remind(null)}
                      className="mt-1 w-full rounded-lg px-2.5 py-1.5 text-left text-[12px] text-faint hover:bg-raised hover:text-foreground"
                    >
                      Remove reminder
                    </button>
                  )}
                </div>
              )}
            </div>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setText(loop.description);
                setEditing((v) => !v);
              }}
              className={action}
            >
              {editing ? "cancel" : "edit"}
            </button>
            <button type="button" disabled={busy} onClick={() => close("dropped")} className={action} title="Not doing this">
              drop
            </button>
          </>
        )}
      </div>
    </li>
  );
}
