/** Labels shared by the People screens. */

import type { PersonSummary } from "@/lib/api";

export function sinceLabel(days: number | null) {
  if (days === null) return "never mentioned";
  if (days <= 0) return "mentioned today";
  if (days === 1) return "mentioned yesterday";
  if (days < 14) return `mentioned ${days} days ago`;
  if (days < 60) return `mentioned ${Math.round(days / 7)} weeks ago`;
  return `not mentioned in ${Math.round(days / 30)} months`;
}

export function birthdayLabel(b: PersonSummary["birthday"]) {
  if (!b) return null;
  if (b.days_until === 0) return "birthday today";
  if (b.days_until === 1) return "birthday tomorrow";
  if (b.days_until <= 30) return `birthday in ${b.days_until} days`;
  return `birthday ${new Date(b.next + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
}
