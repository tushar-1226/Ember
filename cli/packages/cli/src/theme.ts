/**
 * Ember's terminal look.
 *
 * The same rule as the web UI: monochrome, with one muted amber reserved for
 * signalling that something is live right now. Amber never decorates. If it's
 * on screen, something is happening.
 *
 * Nothing here animates. A spinner in a scrollback buffer is noise you can't
 * scroll past later, and it reads as busywork rather than progress. Elapsed
 * seconds say more and leave a readable transcript behind.
 */

export const AMBER = "#d9a066";

export const theme = {
  /** The one accent. Live state only. */
  live: AMBER,
  /** Body text. Left to the terminal's own foreground so themes keep working. */
  body: undefined as string | undefined,
  /** Structure: labels, rules, gutters. */
  muted: "gray",
  /** Secondary detail that shouldn't compete: paths, counts, hints. */
  faint: "gray",
  removed: "red",
  added: "green",
} as const;

/** The marker shown while a turn is in flight. */
export const LIVE_DOT = "●";
/** Everything finished. */
export const DONE_DOT = "·";

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function elapsed(sinceMs: number): string {
  const seconds = Math.round((Date.now() - sinceMs) / 1000);
  if (seconds < 60) return `${seconds}s`;
  return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}
