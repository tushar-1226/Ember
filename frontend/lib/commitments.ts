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
