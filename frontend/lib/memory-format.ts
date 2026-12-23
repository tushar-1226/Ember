/** Display helpers shared by the memory screens. */

import type { Durability, SemanticMemory } from "@/lib/api";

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
