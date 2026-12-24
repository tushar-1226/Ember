/** Due dates for commitments, in the user's local time. */

import type { OpenLoop } from "@/lib/api";

const DAY = 86_400_000;

/** 23:59 local on the given day, so "due today" isn't overdue all afternoon. */
export function endOfLocalDay(d: Date): Date {
  const e = new Date(d);
  e.setHours(23, 59, 0, 0);
  return e;
}

function startOfLocalDay(d: Date): Date {
  const s = new Date(d);
  s.setHours(0, 0, 0, 0);
  return s;
}

/** Calendar days from today to `d` (negative in the past). */
export function daysFromToday(d: Date, now = new Date()): number {
  return Math.round((startOfLocalDay(d).getTime() - startOfLocalDay(now).getTime()) / DAY);
}

export type DuePreset = { label: string; date: Date };

/** Quick choices for a due date or a snooze. */
export function duePresets(now = new Date()): DuePreset[] {
  const plus = (n: number) => endOfLocalDay(new Date(now.getTime() + n * DAY));
  const dow = now.getDay(); // 0 Sunday … 6 Saturday
  const toSaturday = dow === 6 ? 7 : (6 - dow + 7) % 7;
  const toMonday = ((1 - dow + 7) % 7) || 7;
  return [
    { label: "Today", date: plus(0) },
    { label: "Tomorrow", date: plus(1) },
    { label: "This weekend", date: plus(toSaturday) },
    { label: "Next week", date: plus(toMonday) },
  ];
}

/** Quick choices for a reminder: in an hour, this evening, tomorrow morning,
 * and the morning of the due day when that's later. */
export function remindPresets(loop: Pick<OpenLoop, "due_at">, now = new Date()): DuePreset[] {
  const at = (days: number, hour: number) => {
    const d = new Date(now.getTime() + days * DAY);
    d.setHours(hour, 0, 0, 0);
    return d;
  };
  const out: DuePreset[] = [{ label: "In 1 hour", date: new Date(now.getTime() + 3_600_000) }];
  if (now.getHours() < 17) out.push({ label: "This evening", date: at(0, 18) });
  out.push({ label: "Tomorrow morning", date: at(1, 9) });
  if (loop.due_at) {
    const due = new Date(loop.due_at);
    const morning = new Date(due);
    morning.setHours(9, 0, 0, 0);
    if (daysFromToday(due, now) > 1 && morning.getTime() > now.getTime()) {
      out.push({ label: "Morning it's due", date: morning });
    }
  }
  return out;
}

/** "reminder today 17:00", "reminder Fri 09:00", or null when none is pending. */
export function reminderLabel(loop: Pick<OpenLoop, "remind_at" | "reminded_at">, now = new Date()): string | null {
  if (!loop.remind_at || loop.reminded_at) return null;
  const at = new Date(loop.remind_at);
  if (Number.isNaN(at.getTime())) return null;
  const time = at.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  const days = daysFromToday(at, now);
  const day =
    days === 0
      ? "today"
      : days === 1
        ? "tomorrow"
        : days < 7 && days > 0
          ? at.toLocaleDateString(undefined, { weekday: "short" })
          : at.toLocaleDateString(undefined, { day: "numeric", month: "short" });
  return `reminder ${day} ${time}`;
}

/** "overdue by 2 days", "due today", "due Friday", "due 3 Jan", or "no date". */
export function dueLabel(loop: Pick<OpenLoop, "due_at" | "due_hint">, now = new Date()): string {
  if (!loop.due_at) return loop.due_hint ? `"${loop.due_hint}"` : "no date";
  const due = new Date(loop.due_at);
  if (Number.isNaN(due.getTime())) return "no date";
  const days = daysFromToday(due, now);
  if (due.getTime() < now.getTime()) {
    if (days >= 0) return "overdue since today";
    return days === -1 ? "overdue since yesterday" : `overdue by ${-days} days`;
  }
  if (days === 0) return "due today";
  if (days === 1) return "due tomorrow";
  if (days < 7) return `due ${due.toLocaleDateString(undefined, { weekday: "long" })}`;
  const sameYear = due.getFullYear() === now.getFullYear();
  return `due ${due.toLocaleDateString(undefined, { day: "numeric", month: "short", ...(sameYear ? {} : { year: "numeric" }) })}`;
}

export type DueGroup = "overdue" | "today" | "week" | "later" | "undated";

export function dueGroup(loop: Pick<OpenLoop, "due_at">, now = new Date()): DueGroup {
  if (!loop.due_at) return "undated";
  const due = new Date(loop.due_at);
  if (due.getTime() < now.getTime()) return "overdue";
  const days = daysFromToday(due, now);
  if (days <= 0) return "today";
  if (days < 7) return "week";
  return "later";
}

/** Commitments changed somewhere: the sidebar's count listens for this. */
export const LOOPS_CHANGED = "ember:loops-changed";
export function notifyLoopsChanged() {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(LOOPS_CHANGED));
}
