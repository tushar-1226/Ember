"use client";

import { useState } from "react";
import { Reveal } from "@/components/reveal";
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
      setError("Couldn't reach Ember's memory. Is the backend running on :8080?");
    } finally {
      setLoading(false);
    }
  }

  const started = naive !== null;

  return (
    <main className="mx-auto min-h-screen max-w-5xl px-6 pt-36 pb-32">
      <Reveal>
        <p className="font-mono text-xs uppercase tracking-[0.25em] text-ember-amber">
          Retrieval comparison
        </p>
        <h1 className="mt-4 font-display text-4xl font-semibold tracking-tight sm:text-6xl">
          The lab
        </h1>
        <p className="mt-5 max-w-xl text-muted">
          A query, two rankings — plain similarity next to a confidence-and-recency-aware
          re-rank — so you can eyeball whether weighting actually helps, not just claim it does.
        </p>
      </Reveal>

      <Reveal delay={0.08}>
        <div className="mt-10 flex items-center gap-3">
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && compare()}
            placeholder="Try a query, e.g. 'what does the user drink in the morning'"
            className="w-full rounded-full border border-border-soft bg-surface px-5 py-3 text-[15px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-ember-amber/50"
          />
          <button
            onClick={compare}
            disabled={!query.trim() || loading}
            className="shrink-0 rounded-full bg-foreground px-5 py-3 text-sm font-medium text-void transition-transform enabled:hover:scale-[1.03] disabled:opacity-30"
          >
            {loading ? "…" : "Compare"}
          </button>
        </div>
      </Reveal>

      {error && (
        <div className="mt-10 rounded-2xl border border-ember-red/30 bg-surface p-6 text-sm text-muted">
          {error}
        </div>
      )}

      {started && !error && (
        <div className="mt-12 grid gap-8 sm:grid-cols-2">
          <div>
            <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-faint">
              Similarity only
            </p>
            <div className="mt-4 space-y-3">
              {naive!.length === 0 && (
                <p className="text-sm text-faint">No matches.</p>
              )}
              {naive!.map((r, i) => (
                <ResultCard key={i} r={r} rank={i} />
              ))}
            </div>
          </div>
          <div>
            <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-ember-amber">
              Confidence + recency aware
            </p>
            <div className="mt-4 space-y-3">
              {weighted!.length === 0 && (
                <p className="text-sm text-faint">No matches.</p>
              )}
              {weighted!.map((r, i) => (
                <ResultCard key={i} r={r} rank={i} />
              ))}
            </div>
          </div>
        </div>
      )}
    </main>
  );
}
