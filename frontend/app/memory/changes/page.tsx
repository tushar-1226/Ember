"use client";

/**
 * How Ember's picture of the user changed over time.
 *
 * Beliefs are revised, never overwritten, so every change has a before and an
 * after. Changes Ember made on its own wait at the top for the user to confirm
 * or reverse; below them is the full timeline, newest first.
 */

import { useEffect, useMemo, useState } from "react";
import { getBeliefChanges, resolveRevision, type BeliefChange, type RevisionChoice } from "@/lib/api";
import { shortDate } from "@/lib/memory-format";

function monthKey(ts: string | null) {
  if (!ts) return "Undated";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "Undated";
  return d.toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

export default function ChangesPage() {
  const [changes, setChanges] = useState<BeliefChange[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  function load() {
    return getBeliefChanges()
      .then(setChanges)
      .catch(() => setError("Couldn't load the change history."));
  }

  useEffect(() => {
    load();
  }, []);

  async function resolve(id: string, choice: RevisionChoice) {
    setBusyId(id);
    try {
      await resolveRevision(id, choice);
      // keep_old and both change which version is live, so reload rather than guess.
      await load();
    } catch {
      /* leave it queued so the user can retry */
    } finally {
      setBusyId(null);
    }
  }

  const pending = useMemo(() => (changes ?? []).filter((c) => c.pending_review), [changes]);
  const byMonth = useMemo(() => {
    const groups: { month: string; items: BeliefChange[] }[] = [];
    for (const c of changes ?? []) {
      const month = monthKey(c.current.created_at);
      const last = groups[groups.length - 1];
      if (last && last.month === month) last.items.push(c);
      else groups.push({ month, items: [c] });
    }
    return groups;
  }, [changes]);

  if (error) return <p className="text-[14px] text-muted">{error}</p>;
  if (!changes) return <p className="font-mono text-[12px] text-faint">Loading changes</p>;

  if (changes.length === 0) {
    return (
      <div className="rounded-2xl border border-border-soft bg-surface p-8">
        <p className="text-foreground">Nothing has changed yet.</p>
        <p className="mt-2 max-w-xl text-[14px] text-muted">
          When you tell Ember something that replaces what it knew, like a new city or a new job, the old
          belief is kept and the change shows up here.
        </p>
      </div>
    );
  }

  const button =
    "rounded-full border border-border-soft px-3 py-1 text-[12px] text-muted transition-colors hover:border-border hover:text-foreground disabled:opacity-40";

  return (
    <div className="space-y-10">
      {pending.length > 0 && (
        <section aria-labelledby="pending-heading">
          <h2 id="pending-heading" className="flex items-center gap-2 text-[15px] font-medium text-foreground">
            <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden />
            {pending.length === 1 ? "1 change to review" : `${pending.length} changes to review`}
          </h2>
          <p className="mt-1 max-w-xl text-[14px] text-muted">
            Ember is already using the newer version. Nothing was deleted either way.
          </p>
          <div className="mt-4 space-y-3">
            {pending.map((c) => (
              <div key={c.current.id} className="rounded-2xl border border-border bg-surface p-5">
                <p className="text-[14px] text-faint line-through">{c.previous.fact}</p>
                <p className="mt-1 text-[15px] text-foreground">{c.current.fact}</p>
                <p className="mt-2 font-mono text-[11px] text-faint">changed {shortDate(c.current.created_at)}</p>
                <div className="mt-4 flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={busyId === c.current.id}
                    onClick={() => resolve(c.current.id, "keep_new")}
                    className="rounded-full bg-foreground px-3 py-1 text-[12px] font-medium text-void disabled:opacity-40"
                  >
                    That&apos;s right
                  </button>
                  <button
                    type="button"
                    disabled={busyId === c.current.id}
                    onClick={() => resolve(c.current.id, "keep_old")}
                    className={button}
                  >
                    No, the old one
                  </button>
                  <button
                    type="button"
                    disabled={busyId === c.current.id}
                    onClick={() => resolve(c.current.id, "both")}
                    className={button}
                  >
                    Both are true
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section aria-labelledby="timeline-heading">
        <h2 id="timeline-heading" className="text-[15px] font-medium text-foreground">
          Timeline
        </h2>
        <p className="mt-1 max-w-xl text-[14px] text-muted">Every belief that replaced an earlier one, newest first.</p>
        <div className="mt-6 space-y-8">
          {byMonth.map((g) => (
            <div key={g.month}>
              <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">{g.month}</p>
              <ol className="mt-3 space-y-4 border-l border-border-soft pl-5">
                {g.items.map((c) => (
                  <li key={c.current.id} className="relative">
                    <span
                      className={`absolute -left-[24px] top-[7px] h-1.5 w-1.5 rounded-full ${
                        c.pending_review ? "bg-accent" : "bg-faint"
                      }`}
                      aria-hidden
                    />
                    <p className="text-[14px] text-faint line-through">{c.previous.fact}</p>
                    <p className="text-[14px] text-foreground">{c.current.fact}</p>
                    <p className="mt-1 font-mono text-[11px] text-faint">
                      {shortDate(c.previous.created_at)} to {shortDate(c.current.created_at)}
                      {c.pending_review ? " · awaiting review" : ""}
                      {c.current.status === "superseded" ? " · later replaced again" : ""}
                    </p>
                  </li>
                ))}
              </ol>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
