/** Display helpers shared by the memory screens. */

import type { Durability, ExpirySource, SemanticMemory } from "@/lib/api";

export function shortDate(ts: string | null | undefined): string {
  if (!ts) return "undated";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "undated";
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", ...(sameYear ? {} : { year: "numeric" }) });
}

export const DURABILITY_LABEL: Record<Durability, string> = {
  stable: "lasting",
  slow: "changes slowly",
  transient: "temporary",
};

export const DURABILITY_HELP: Record<Durability, string> = {
  stable: "Likely true for years, like a name or an allergy.",
  slow: "True for months, then it may change, like a job or a city.",
  transient: "True for a short while, like a trip or a deadline.",
};

/** Mirrors the backend: a transient fact with no stated end counts for 30 days. */
const TRANSIENT_DEFAULT_WINDOW_DAYS = 30;

export type Validity =
  | { state: "none" }
  | { state: "until"; date: string }
  | { state: "ended"; date: string };

/** Whether a fact is still in its validity window, judged on `now`. */
export function validityOf(m: Pick<SemanticMemory, "durability" | "valid_until" | "timestamp">, now = new Date()): Validity {
  if (m.durability !== "transient") return { state: "none" };
  let end = m.valid_until ? new Date(m.valid_until) : null;
  if ((!end || Number.isNaN(end.getTime())) && m.timestamp) {
    const learned = new Date(m.timestamp);
    if (!Number.isNaN(learned.getTime())) {
      end = new Date(learned.getTime() + TRANSIENT_DEFAULT_WINDOW_DAYS * 86_400_000);
    }
  }
  if (!end || Number.isNaN(end.getTime())) return { state: "none" };
  const iso = end.toISOString();
  return end.getTime() >= now.getTime() ? { state: "until", date: iso } : { state: "ended", date: iso };
}

// --- Expiry -----------------------------------------------------------------

/** The backend sends UTC without a zone; read it as UTC, not local time. */
export function parseUtc(ts: string | null | undefined): Date | null {
  if (!ts) return null;
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(ts) ? ts : `${ts}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

export const EXPIRY_SOURCE_LABEL: Record<ExpirySource, string> = {
  user: "You set this date.",
  chat: "You asked for this in chat.",
  mcp: "An AI tool set this date when it saved the memory.",
  policy: "Set by your rule for this category in Privacy.",
};

export const EXPIRY_PRESETS: { label: string; days?: number; months?: number }[] = [
  { label: "1 week", days: 7 },
  { label: "1 month", months: 1 },
  { label: "3 months", months: 3 },
];

export function presetDate(p: { days?: number; months?: number }, from = new Date()): Date {
  const d = new Date(from);
  if (p.days) d.setDate(d.getDate() + p.days);
  if (p.months) d.setMonth(d.getMonth() + p.months);
  return d;
}

/** "forgets today", "forgets tomorrow", "forgets in 5 days", "forgets Mar 3". */
export function expiryLabel(ts: string | null | undefined, now = new Date()): string | null {
  const d = parseUtc(ts);
  if (!d) return null;
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((day(d) - day(now)) / 86_400_000);
  if (days <= 0) return "forgets today";
  if (days === 1) return "forgets tomorrow";
  if (days < 14) return `forgets in ${days} days`;
  return `forgets ${shortDate(d.toISOString())}`;
}

/** Days until a date, from now (negative once past). */
export function daysUntil(ts: string | null | undefined, now = new Date()): number | null {
  const d = parseUtc(ts);
  return d ? (d.getTime() - now.getTime()) / 86_400_000 : null;
}
