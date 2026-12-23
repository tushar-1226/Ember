"use client";

/**
 * Ember as it stood on a past date.
 *
 * Possible only because beliefs are revised rather than overwritten: each fact
 * knows when it was learned and when it stopped being true, so the whole set
 * can be replayed. What makes this worth showing isn't the list — it's the
 * diff. Seeing which beliefs have since changed is the clearest evidence that
 * memory here is a record over time, not a bag of current facts.
 *
 * A slider runs from the first thing Ember learned to today; the snapshot
 * loads once the slider settles, so dragging doesn't fire a request per step.
 */

import { useEffect, useRef, useState } from "react";
import { getMemoryAsOf, type MemorySnapshot } from "@/lib/api";

const DAY = 86_400_000;

function isoDay(d: Date): string {
  return d.toISOString().slice(0, 10);
}

function pretty(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, { month: "long", day: "numeric", year: "numeric" });
}

export function TimeTravel({ oldest }: { oldest?: string | null }) {
  const today = new Date();
  const start = (() => {
    const d = oldest ? new Date(oldest) : null;
    if (d && !Number.isNaN(d.getTime()) && d < today) return d;
    return new Date(today.getTime() - 180 * DAY);
  })();
  const span = Math.max(1, Math.round((today.getTime() - start.getTime()) / DAY));

  // Days back from today; start three months back, or at the beginning if that's sooner.
  const [daysBack, setDaysBack] = useState(Math.min(90, span));
  const [snapshot, setSnapshot] = useState<MemorySnapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const request = useRef(0);

  const target = isoDay(new Date(today.getTime() - daysBack * DAY));

  useEffect(() => {
    const id = ++request.current;
    const timer = setTimeout(async () => {
      setLoading(true);
      setError(null);
      try {
        const snap = await getMemoryAsOf(target);
        if (id === request.current) setSnapshot(snap);
      } catch {
        if (id === request.current) {
          setError("Couldn't reconstruct that date.");
          setSnapshot(null);
        }
      } finally {
        if (id === request.current) setLoading(false);
      }
    }, 300);
    return () => clearTimeout(timer);
  }, [target]);

  function jumpTo(iso: string) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return;
    setDaysBack(Math.min(span, Math.max(0, Math.round((today.getTime() - d.getTime()) / DAY))));
  }

  return (
    <div>
      <p className="max-w-xl text-[14px] text-muted">
        Beliefs are replaced, never erased, so Ember can be read back as it stood on any past day.
      </p>

      <div className="mt-6 rounded-2xl border border-border-soft bg-surface p-5">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <p className="text-[15px] text-foreground">{pretty(target)}</p>
          <p className="font-mono text-[11px] text-faint">
            {daysBack === 0 ? "today" : `${daysBack} ${daysBack === 1 ? "day" : "days"} ago`}
          </p>
        </div>
        <input
          type="range"
          min={0}
          max={span}
          // The slider reads left to right, past to present.
          value={span - daysBack}
          onChange={(e) => setDaysBack(span - Number(e.target.value))}
          aria-label="Date to look back to"
          aria-valuetext={pretty(target)}
          className="mt-4 w-full accent-[var(--color-foreground)]"
        />
        <div className="mt-1 flex justify-between font-mono text-[10px] text-faint">
          <span>{pretty(isoDay(start))}</span>
          <span>today</span>
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <input
            type="date"
            value={target}
            min={isoDay(start)}
            max={isoDay(today)}
            onChange={(e) => jumpTo(e.target.value)}
            aria-label="Pick a date"
            className="rounded-lg border border-border-soft bg-void px-3 py-1.5 font-mono text-[12px] text-foreground focus:outline-none focus:ring-1 focus:ring-foreground/30"
          />
          {[1, 3, 6, 12].map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setDaysBack(Math.min(span, m * 30))}
              className="rounded-full border border-border-soft px-3 py-1 font-mono text-[11px] text-muted transition-colors hover:text-foreground"
            >
              {m === 12 ? "1 year ago" : `${m} ${m === 1 ? "month" : "months"} ago`}
            </button>
          ))}
        </div>
      </div>

      <div className="mt-6" aria-live="polite">
        {error && <p className="text-[14px] text-muted">{error}</p>}
        {!error && snapshot && (
          <div className={loading ? "opacity-60" : ""}>
            <p className="font-mono text-[11px] text-muted">
              On {pretty(snapshot.as_of)}, Ember held {snapshot.count} {snapshot.count === 1 ? "belief" : "beliefs"} about you
              {snapshot.changed_since > 0 && ` · ${snapshot.changed_since} since changed`}
              {snapshot.learned_since > 0 && ` · ${snapshot.learned_since} learned since`}
            </p>

            {snapshot.facts.length === 0 ? (
              <p className="mt-4 text-[14px] text-faint">Nothing yet. Ember hadn&apos;t learned anything about you by then.</p>
            ) : (
              <ul className="mt-4 space-y-1.5">
                {snapshot.facts.map((f) => (
                  <li
                    key={f.id}
                    className="flex items-start gap-3 rounded-xl border border-border-soft bg-surface px-4 py-2.5"
                  >
                    <span
                      className={`min-w-0 flex-1 text-[14px] leading-snug ${
                        f.since_revised ? "text-muted" : "text-foreground"
                      }`}
                    >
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
        {!error && !snapshot && loading && <p className="font-mono text-[12px] text-faint">Looking back</p>}
      </div>
    </div>
  );
}
