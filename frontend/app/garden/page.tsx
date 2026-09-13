"use client";

import { useEffect, useState } from "react";
import { Reveal } from "@/components/reveal";
import { FactHistory } from "@/components/fact-history";
import { TimeTravel } from "@/components/time-travel";
import {
  getSemanticMemories,
  getMemoryStats,
  correctMemory,
  pinMemory,
  deleteMemoryFact,
  getLatestReflection,
  getFadingMemories,
  keepMemory,
  getRevisions,
  resolveRevision,
  type SemanticMemory,
  type MemoryStats,
  type WeeklyReflection,
  type SemanticFact,
  type Revision,
  type RevisionChoice,
} from "@/lib/api";

const FADING_DISMISS_KEY = "ember_fading_dismissed_at";
const FADING_DISMISS_HOURS = 24;

function EmberDot({ strength }: { strength: number }) {
  // Monochrome: a plain white dot whose opacity (not colour or glow) conveys strength.
  return (
    <span
      aria-hidden
      className="relative grid h-4 w-4 place-items-center"
      style={{ opacity: 0.35 + strength * 0.65 }}
    >
      <span className="h-2 w-2 rounded-full bg-foreground" />
    </span>
  );
}

function formatSource(ts: string | null): string {
  if (!ts) return "unknown";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "unknown";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export default function GardenPage() {
  const [memories, setMemories] = useState<SemanticMemory[] | null>(null);
  const [stats, setStats] = useState<MemoryStats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [reflection, setReflection] = useState<WeeklyReflection | null>(null);
  const [reflectionOpen, setReflectionOpen] = useState(false);
  const [fading, setFading] = useState<SemanticFact[]>([]);
  const [fadingDismissed, setFadingDismissed] = useState(false);
  const [fadingBusyId, setFadingBusyId] = useState<string | null>(null);
  const [revisions, setRevisions] = useState<Revision[]>([]);
  const [revisionBusyId, setRevisionBusyId] = useState<string | null>(null);
  const [historyId, setHistoryId] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    Promise.all([getSemanticMemories(), getMemoryStats().catch(() => null)])
      .then(([mems, st]) => {
        if (!alive) return;
        // brightest (highest confidence) first
        setMemories([...mems].sort((a, b) => (b.confidence ?? 1) - (a.confidence ?? 1)));
        setStats(st);
      })
      .catch(() => alive && setError("Couldn't reach Ember's memory. Is the backend running on :8080?"));
    getLatestReflection()
      .then((r) => alive && setReflection(r.reflection))
      .catch(() => {
        /* reflection is a bonus surface — stay quiet if it's unavailable */
      });
    getFadingMemories()
      .then((f) => alive && setFading(f))
      .catch(() => {
        /* same — a gentle nudge, not critical */
      });
    getRevisions()
      .then((r) => alive && setRevisions(r))
      .catch(() => {
        /* the garden still works without the revision review */
      });
    const dismissedAt = localStorage.getItem(FADING_DISMISS_KEY);
    if (dismissedAt) {
      const hoursSince = (Date.now() - new Date(dismissedAt).getTime()) / 3_600_000;
      setFadingDismissed(hoursSince < FADING_DISMISS_HOURS);
    }
    return () => {
      alive = false;
    };
  }, []);

  function dismissFading() {
    localStorage.setItem(FADING_DISMISS_KEY, new Date().toISOString());
    setFadingDismissed(true);
  }

  async function keepFading(id: string) {
    setFadingBusyId(id);
    try {
      await keepMemory(id);
      setFading((prev) => prev.filter((f) => f.id !== id));
    } catch {
      // leave it in the list so the user can retry
    } finally {
      setFadingBusyId(null);
    }
  }

  async function releaseFading(id: string) {
    if (!confirm("Let this memory go? This can't be undone.")) return;
    setFadingBusyId(id);
    try {
      await deleteMemoryFact(id);
      setFading((prev) => prev.filter((f) => f.id !== id));
      setMemories((prev) => prev && prev.filter((m) => m.id !== id));
    } catch {
      setFadingBusyId(null);
    }
  }

  async function resolveOne(id: string, choice: RevisionChoice) {
    setRevisionBusyId(id);
    try {
      await resolveRevision(id, choice);
      setRevisions((prev) => prev.filter((r) => r.current.id !== id));
      // keep_old and both change which facts are live, so the list below is
      // now stale — refetch rather than guess at the new state.
      if (choice !== "keep_new") {
        const mems = await getSemanticMemories();
        setMemories([...mems].sort((a, b) => (b.confidence ?? 1) - (a.confidence ?? 1)));
      }
    } catch {
      // leave it queued so the user can retry
    } finally {
      setRevisionBusyId(null);
    }
  }

  function startEdit(m: SemanticMemory) {
    setEditingId(m.id);
    setEditText(m.fact);
  }

  function cancelEdit() {
    setEditingId(null);
    setEditText("");
  }

  async function saveEdit(id: string) {
    const text = editText.trim();
    if (!text) return;
    setBusyId(id);
    try {
      const { id: revisedId } = await correctMemory(id, text);
      // The correction is stored as a new version, so the row's id moves with
      // it — keep local state on the live one or pin/forget/history would all
      // target the superseded copy.
      setMemories((prev) =>
        prev &&
        prev.map((m) => (m.id === id ? { ...m, id: revisedId || m.id, fact: text } : m))
      );
      if (historyId === id) setHistoryId(revisedId || id);
      cancelEdit();
    } catch {
      // leave edit mode open so the user can retry
    } finally {
      setBusyId(null);
    }
  }

  async function togglePin(m: SemanticMemory) {
    setBusyId(m.id);
    try {
      await pinMemory(m.id, !m.pinned);
      setMemories((prev) => prev && prev.map((x) => (x.id === m.id ? { ...x, pinned: !m.pinned } : x)));
    } catch {
      // no-op — memory stays in its last known state
    } finally {
      setBusyId(null);
    }
  }

  async function forget(id: string) {
    if (!confirm("Forget this memory? This can't be undone.")) return;
    setBusyId(id);
    try {
      await deleteMemoryFact(id);
      setMemories((prev) => prev && prev.filter((m) => m.id !== id));
    } catch {
      setBusyId(null);
    }
  }

  return (
    <main className="mx-auto min-h-screen max-w-6xl px-6 pt-36 pb-32">
      <Reveal>
        <p className="font-mono text-xs uppercase tracking-[0.25em] text-ember-amber">
          What I know about you
        </p>
        <h1 className="mt-4 font-display text-4xl font-semibold tracking-tight sm:text-6xl">
          The garden
        </h1>
        <p className="mt-5 max-w-xl text-muted">
          Every memory is an ember. The ones you keep alive glow bright; the ones that
          stop mattering quietly fade.
        </p>
        {stats && (
          <div className="mt-6 flex flex-wrap gap-2 font-mono text-[11px] text-muted">
            <span className="rounded-full border border-border-soft bg-surface px-3 py-1">
              {stats.semantic_count} facts
            </span>
            <span className="rounded-full border border-border-soft bg-surface px-3 py-1">
              {stats.procedural_count} workflows
            </span>
            {stats.revised_count ? (
              <span className="rounded-full border border-border-soft bg-surface px-3 py-1">
                {stats.revised_count} revised
              </span>
            ) : null}
            {stats.avg_confidence != null && (
              <span className="rounded-full border border-border-soft bg-surface px-3 py-1">
                avg confidence {(stats.avg_confidence * 100).toFixed(0)}%
              </span>
            )}
          </div>
        )}
      </Reveal>

      {reflection && (
        <Reveal delay={0.08}>
          <div className="mt-10 rounded-2xl border border-border-soft bg-surface p-6">
            <button
              type="button"
              onClick={() => setReflectionOpen((v) => !v)}
              className="flex w-full items-center justify-between gap-4 text-left"
            >
              <div>
                <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-ember-amber">
                  This week
                </p>
                <p
                  className={
                    reflectionOpen
                      ? "mt-3 max-w-2xl text-[15px] leading-relaxed text-foreground"
                      : "mt-3 max-w-2xl truncate text-[15px] leading-relaxed text-foreground"
                  }
                >
                  {reflection.summary}
                </p>
              </div>
              <span className="shrink-0 font-mono text-[11px] uppercase tracking-widest text-faint">
                {reflectionOpen ? "collapse" : "expand"}
              </span>
            </button>
          </div>
        </Reveal>
      )}

      {revisions.length > 0 && (
        <Reveal delay={0.09}>
          <div className="mt-10 rounded-2xl border border-border-soft bg-surface p-6">
            <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-ember-amber">
              {revisions.length === 1 ? "Something changed" : `${revisions.length} things changed`}
            </p>
            <p className="mt-3 max-w-xl text-muted">
              Ember is going with the newer version. Tell it if that&apos;s wrong — nothing
              was deleted either way.
            </p>
            <div className="mt-5 space-y-2">
              {revisions.map((r) => {
                const isBusy = revisionBusyId === r.current.id;
                return (
                  <div
                    key={r.current.id}
                    className="rounded-xl border border-border-soft bg-void/40 px-4 py-3"
                  >
                    <p className="text-[14px] leading-snug text-faint line-through">
                      {r.previous.fact}
                    </p>
                    <p className="mt-1 text-[14px] leading-snug text-foreground">
                      {r.current.fact}
                    </p>
                    <div className="mt-3 flex flex-wrap items-center gap-4 font-mono text-[11px] uppercase tracking-widest">
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => resolveOne(r.current.id, "keep_new")}
                        className="text-faint transition-colors hover:text-ember-amber disabled:opacity-40"
                      >
                        that&apos;s right
                      </button>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => resolveOne(r.current.id, "keep_old")}
                        className="text-faint transition-colors hover:text-foreground disabled:opacity-40"
                      >
                        no, the old one
                      </button>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => resolveOne(r.current.id, "both")}
                        className="text-faint transition-colors hover:text-foreground disabled:opacity-40"
                      >
                        both are true
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </Reveal>
      )}

      {fading.length > 0 && !fadingDismissed && (
        <Reveal delay={0.1}>
          <div className="mt-10 rounded-2xl border border-border-soft bg-surface p-6">
            <div className="flex items-center justify-between gap-4">
              <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-ember-amber">
                {fading.length} {fading.length === 1 ? "memory is" : "memories are"} fading
              </p>
              <button
                type="button"
                onClick={dismissFading}
                className="font-mono text-[11px] uppercase tracking-widest text-faint transition-colors hover:text-foreground"
              >
                review later
              </button>
            </div>
            <p className="mt-3 max-w-xl text-muted">
              These haven't come up in a while. Keep the ones that still matter, or let the rest go.
            </p>
            <div className="mt-5 space-y-2">
              {fading.map((f) => {
                const isBusy = fadingBusyId === f.id;
                return (
                  <div
                    key={f.id}
                    className="flex items-center justify-between gap-4 rounded-xl border border-border-soft bg-void/40 px-4 py-3"
                  >
                    <p className="min-w-0 truncate text-[14px] text-foreground">{f.fact}</p>
                    <div className="flex shrink-0 items-center gap-3 font-mono text-[11px] uppercase tracking-widest">
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => keepFading(f.id)}
                        className="text-faint transition-colors hover:text-ember-amber disabled:opacity-40"
                      >
                        keep
                      </button>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => releaseFading(f.id)}
                        className="text-faint transition-colors hover:text-ember-red disabled:opacity-40"
                      >
                        release
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </Reveal>
      )}

      <Reveal delay={0.12}>
        <TimeTravel />
      </Reveal>

      {error && (
        <div className="mt-16 rounded-2xl border border-ember-red/30 bg-surface p-6 text-sm text-muted">
          {error}
        </div>
      )}

      {!error && memories === null && (
        <p className="mt-16 font-mono text-sm text-faint">Gathering embers…</p>
      )}

      {!error && memories?.length === 0 && (
        <div className="mt-16 rounded-2xl border border-border-soft bg-surface p-8 text-muted">
          <p>No memories yet. Head to{" "}
            <a href="/reflect" className="text-ember-gold underline-offset-4 hover:underline">
              Reflect
            </a>{" "}
            and tell Ember something — it will start remembering what matters.
          </p>
        </div>
      )}

      {memories && memories.length > 0 && (
        <div className="mt-16 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {memories.map((m, i) => {
            const strength = m.confidence ?? 1;
            const isEditing = editingId === m.id;
            const isBusy = busyId === m.id;
            return (
              <Reveal key={m.id} delay={i * 0.04}>
                <div
                  data-cursor="hot"
                  className="group relative overflow-hidden rounded-2xl border border-border-soft bg-surface p-6 transition-colors hover:border-border"
                  style={{ opacity: isEditing ? 1 : 0.55 + strength * 0.45 }}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-[11px] uppercase tracking-widest text-faint">
                      {m.category || m.entity || "Memory"}
                    </span>
                    <div className="flex items-center gap-3">
                      <div className="hidden items-center gap-2.5 group-hover:flex">
                        <button
                          type="button"
                          aria-label="Edit memory"
                          disabled={isBusy}
                          onClick={() => (isEditing ? cancelEdit() : startEdit(m))}
                          className="font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground disabled:opacity-40"
                        >
                          {isEditing ? "cancel" : "edit"}
                        </button>
                        <button
                          type="button"
                          aria-label="Show how this memory changed"
                          onClick={() => setHistoryId((cur) => (cur === m.id ? null : m.id))}
                          className="font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground"
                        >
                          {historyId === m.id ? "hide" : "history"}
                        </button>
                        <button
                          type="button"
                          aria-label={m.pinned ? "Unpin memory" : "Pin memory"}
                          disabled={isBusy}
                          onClick={() => togglePin(m)}
                          className="font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground disabled:opacity-40"
                        >
                          {m.pinned ? "unpin" : "pin"}
                        </button>
                        <button
                          type="button"
                          aria-label="Forget memory"
                          disabled={isBusy}
                          onClick={() => forget(m.id)}
                          className="font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-ember-red disabled:opacity-40"
                        >
                          forget
                        </button>
                      </div>
                      <EmberDot strength={strength} />
                    </div>
                  </div>

                  {isEditing ? (
                    <div className="mt-6">
                      <textarea
                        autoFocus
                        value={editText}
                        onChange={(e) => setEditText(e.target.value)}
                        rows={3}
                        className="w-full resize-none rounded-lg border border-border-soft bg-void px-3 py-2 text-[15px] leading-relaxed text-foreground focus:outline-none focus:ring-1 focus:ring-ember-amber/50"
                      />
                      <div className="mt-3 flex items-center gap-3 font-mono text-[11px]">
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => saveEdit(m.id)}
                          className="rounded-full border border-border-soft px-3 py-1 uppercase tracking-widest text-foreground transition-colors hover:border-ember-amber disabled:opacity-40"
                        >
                          {isBusy ? "saving…" : "save"}
                        </button>
                        <button
                          type="button"
                          onClick={cancelEdit}
                          className="uppercase tracking-widest text-faint transition-colors hover:text-foreground"
                        >
                          cancel
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="mt-6 text-[15px] leading-relaxed text-foreground">{m.fact}</p>
                  )}

                  {historyId === m.id && <FactHistory factId={m.id} />}

                  <div className="mt-6 flex items-center gap-2 font-mono text-[11px] text-faint">
                    <span className="h-1 w-1 rounded-full bg-ember-amber/70" />
                    {m.entity ? `${m.entity} · ` : ""}remembered · {formatSource(m.timestamp)}
                  </div>
                  <div className="mt-4 flex flex-wrap items-center gap-2">
                    {m.pinned && (
                      <span className="inline-block rounded-full border border-ember-amber/40 px-2.5 py-1 font-mono text-[10px] uppercase tracking-widest text-ember-amber">
                        pinned
                      </span>
                    )}
                    {!m.pinned && strength < 0.3 && (
                      <span className="inline-block rounded-full border border-border-soft px-2.5 py-1 font-mono text-[10px] uppercase tracking-widest text-faint">
                        fading
                      </span>
                    )}
                  </div>
                </div>
              </Reveal>
            );
          })}
        </div>
      )}
    </main>
  );
}
