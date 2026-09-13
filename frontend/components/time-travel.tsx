"use client";

/**
 * Ember as it stood on a past date.
 *
 * Possible only because beliefs are revised rather than overwritten: each fact
 * knows when it was learned and when it stopped being true, so the whole set
 * can be replayed. What makes this worth showing isn't the list — it's the
 * diff. Seeing which beliefs have since changed is the clearest evidence that
 * memory here is a record over time, not a bag of current facts.
 */

import { useState } from "react";
import { getMemoryAsOf, type MemorySnapshot } from "@/lib/api";

function monthsAgo(n: number): string {
  const d = new Date();
  d.setMonth(d.getMonth() - n);
  return d.toISOString().slice(0, 10);
}

function pretty(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, { month: "long", day: "numeric", year: "numeric" });
}

export function TimeTravel() {
  const [date, setDate] = useState(monthsAgo(3));
  const [snapshot, setSnapshot] = useState<MemorySnapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function look(target: string) {
    setDate(target);
    if (!target) return;
    setLoading(true);
    setError(null);
    try {
      setSnapshot(await getMemoryAsOf(target));
    } catch {
      setError("Couldn't reconstruct that date.");
      setSnapshot(null);
    } finally {
      setLoading(false);
    }
  }

  const today = new Date().toISOString().slice(0, 10);

  return (
    <div className="mt-10 rounded-2xl border border-border-soft bg-surface p-6">
      <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-ember-amber">
        What Ember knew
      </p>
      <p className="mt-3 max-w-xl text-muted">
        Beliefs are replaced, never erased — so Ember can be read back as it stood on any
        past day.
      </p>

      <div className="mt-5 flex flex-wrap items-center gap-3">
        <input
          type="date"
          value={date}
          max={today}
          onChange={(e) => look(e.target.value)}
          className="rounded-lg border border-border-soft bg-void px-3 py-1.5 font-mono text-[12px] text-foreground focus:outline-none focus:ring-1 focus:ring-ember-amber/50"
        />
        {[1, 3, 6].map((m) => (
          <button
            key={m}
            type="button"
            onClick={() => look(monthsAgo(m))}
            className="font-mono text-[11px] uppercase tracking-widest text-faint transition-colors hover:text-foreground"
          >
            {m}m ago
          </button>
        ))}
      </div>

      {loading && <p className="mt-5 font-mono text-[11px] text-faint">Looking back…</p>}
      {error && <p className="mt-5 font-mono text-[11px] text-faint">{error}</p>}

      {snapshot && !loading && (
        <div className="mt-5">
          <p className="font-mono text-[11px] text-muted">
            On {pretty(snapshot.as_of)}, Ember held {snapshot.count}{" "}
            {snapshot.count === 1 ? "belief" : "beliefs"} about you
            {snapshot.changed_since > 0 && ` · ${snapshot.changed_since} since changed`}
            {snapshot.learned_since > 0 && ` · ${snapshot.learned_since} learned since`}
          </p>

          {snapshot.facts.length === 0 ? (
            <p className="mt-4 text-[14px] text-faint">
              Nothing yet — Ember hadn&apos;t learned anything about you by then.
            </p>
          ) : (
            <ul className="mt-4 space-y-1.5">
              {snapshot.facts.map((f) => (
                <li
                  key={f.id}
                  className="flex items-start gap-3 rounded-xl border border-border-soft bg-void/40 px-4 py-2.5"
                >
                  <span className="min-w-0 flex-1 text-[14px] leading-snug text-foreground">
                    {f.fact}
                  </span>
                  {f.since_revised && (
                    <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.2em] text-faint">
                      since changed
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
