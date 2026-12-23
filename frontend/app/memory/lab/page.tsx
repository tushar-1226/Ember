"use client";

/**
 * One query, two rankings: plain similarity next to the confidence- and
 * recency-aware ranking the agent actually uses, to see what weighting changes.
 */

import { useState } from "react";
import { getMemoryLab, type LabResult } from "@/lib/api";

function ResultCard({ r, rank }: { r: LabResult; rank: number }) {
  return (
    <div className="rounded-xl border border-border-soft bg-surface p-4">
      <div className="flex items-center justify-between font-mono text-[11px] text-faint">
        <span>#{rank + 1}</span>
        <span>score {r.score.toFixed(3)}</span>
      </div>
      <p className="mt-2 text-[14px] leading-relaxed text-foreground">{r.content}</p>
      {r.confidence != null && (
        <p className="mt-2 font-mono text-[11px] text-faint">confidence {(r.confidence * 100).toFixed(0)}%</p>
      )}
    </div>
  );
}

export default function LabPage() {
  const [query, setQuery] = useState("");
  const [naive, setNaive] = useState<LabResult[] | null>(null);
  const [weighted, setWeighted] = useState<LabResult[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function compare() {
    const q = query.trim();
    if (!q || loading) return;
    setLoading(true);
    setError(null);
    try {
      const r = await getMemoryLab(q);
      setNaive(r.naive);
      setWeighted(r.weighted);
    } catch {
      setError("Couldn't reach Ember's memory.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div>
      <p className="max-w-2xl text-[14px] text-muted">
        Ask what Ember would recall for a question. On the left, plain similarity; on the right, the ranking
        the agent uses, which also weighs confidence and whether a fact is still current.
      </p>

      <form
        className="mt-6 flex items-center gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          compare();
        }}
      >
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="e.g. what do I drink in the morning"
          aria-label="Query"
          className="w-full rounded-xl border border-border-soft bg-surface px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30"
        />
        <button
          type="submit"
          disabled={!query.trim() || loading}
          className="shrink-0 rounded-xl bg-foreground px-4 py-2.5 text-[13px] font-medium text-void disabled:opacity-30"
        >
          {loading ? "Comparing" : "Compare"}
        </button>
      </form>

      {error && <p className="mt-6 text-[14px] text-muted">{error}</p>}

      {naive && weighted && !error && (
        <div className="mt-8 grid gap-8 sm:grid-cols-2">
          {[
            { title: "Similarity only", rows: naive },
            { title: "What the agent uses", rows: weighted },
          ].map((col) => (
            <div key={col.title}>
              <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-faint">{col.title}</p>
              <div className="mt-3 space-y-3">
                {col.rows.length === 0 && <p className="text-[14px] text-faint">No matches.</p>}
                {col.rows.map((r, i) => (
                  <ResultCard key={i} r={r} rank={i} />
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
