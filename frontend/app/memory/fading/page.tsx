"use client";

/**
 * Memories that haven't come up in a while. Keeping one resets its decay;
 * letting it go deletes it. Pinned memories never fade, so they never appear.
 */

import { useEffect, useState } from "react";
import { deleteMemoryFact, getFadingMemories, keepMemory, type SemanticFact } from "@/lib/api";
import { shortDate } from "@/lib/memory-format";
import { confirmAction, toastError } from "@/components/feedback";

export default function FadingPage() {
  const [fading, setFading] = useState<SemanticFact[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  useEffect(() => {
    getFadingMemories()
      .then(setFading)
      .catch(() => setError("Couldn't load fading memories."));
  }, []);

  async function keep(id: string) {
    setBusyId(id);
    try {
      await keepMemory(id);
      setFading((prev) => prev && prev.filter((f) => f.id !== id));
    } catch {
      /* leave it listed so the user can retry */
    } finally {
      setBusyId(null);
    }
  }

  async function release(id: string) {
    const ok = await confirmAction({
      title: "Let this memory go?",
      body: "This can't be undone.",
      confirmLabel: "Let it go",
      danger: true,
    });
    if (!ok) return;
    setBusyId(id);
    try {
      await deleteMemoryFact(id);
      setFading((prev) => prev && prev.filter((f) => f.id !== id));
    } catch (e) {
      toastError(e, "Couldn't let that memory go. Try again.");
    } finally {
      setBusyId(null);
    }
  }

  if (error) return <p className="text-[14px] text-muted">{error}</p>;
  if (!fading) return <p className="font-mono text-[12px] text-faint">Loading</p>;

  return (
    <div>
      <p className="max-w-xl text-[14px] text-muted">
        These haven&apos;t come up in a while. Keep the ones that still matter, or let the rest go. Pinned
        memories never fade.
      </p>

      {fading.length === 0 ? (
        <div className="mt-6 rounded-2xl border border-border-soft bg-surface p-8">
          <p className="text-foreground">Nothing is fading.</p>
          <p className="mt-2 text-[14px] text-muted">Every memory has come up recently enough to stay strong.</p>
        </div>
      ) : (
        <ul className="mt-6 space-y-2">
          {fading.map((f) => (
            <li
              key={f.id}
              className="flex flex-col gap-3 rounded-xl border border-border-soft bg-surface px-4 py-3 sm:flex-row sm:items-center"
            >
              <div className="min-w-0 flex-1">
                <p className="text-[14px] text-foreground">{f.fact}</p>
                <p className="mt-0.5 font-mono text-[11px] text-faint">
                  last came up {shortDate(f.last_accessed || f.timestamp)}
                  {f.strength != null ? ` · strength ${Math.round(f.strength * 100)}%` : ""}
                </p>
              </div>
              <div className="flex shrink-0 gap-2">
                <button
                  type="button"
                  disabled={busyId === f.id}
                  onClick={() => keep(f.id)}
                  className="rounded-full bg-foreground px-3 py-1 text-[12px] font-medium text-void disabled:opacity-40"
                >
                  Keep
                </button>
                <button
                  type="button"
                  disabled={busyId === f.id}
                  onClick={() => release(f.id)}
                  className="rounded-full border border-border-soft px-3 py-1 text-[12px] text-muted transition-colors hover:text-foreground disabled:opacity-40"
                >
                  Let go
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
