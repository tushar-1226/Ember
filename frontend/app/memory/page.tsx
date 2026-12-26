"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { FactHistory } from "@/components/fact-history";
import { confirmAction, toastError } from "@/components/feedback";
import { humanize } from "@/lib/errors";
import {
  getSemanticMemories,
  getMemoryStats,
  correctMemory,
  pinMemory,
  deleteMemoryFact,
  getLatestReflection,
  getFadingMemories,
  getRevisions,
  learnedViaApp,
  setMemoryExpiry,
  setMemoryResurface,
  type SemanticMemory,
  type MemoryStats,
  type WeeklyReflection,
  type Durability,
} from "@/lib/api";
import {
  DURABILITY_HELP,
  DURABILITY_LABEL,
  EXPIRY_PRESETS,
  EXPIRY_SOURCE_LABEL,
  daysUntil,
  expiryLabel,
  presetDate,
  shortDate,
  validityOf,
} from "@/lib/memory-format";

type Filter = "all" | "pinned" | Durability | "ended" | "expiring";
type Sort = "strongest" | "newest" | "oldest";

const FILTERS: { key: Filter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "pinned", label: "Pinned" },
  { key: "stable", label: "Lasting" },
  { key: "slow", label: "Changes slowly" },
  { key: "transient", label: "Temporary" },
  { key: "ended", label: "Ended" },
  { key: "expiring", label: "Will be forgotten" },
];

/** Shown as "will be forgotten soon" on the page; matches the backend's default. */
const EXPIRING_SOON_DAYS = 30;

/** yyyy-mm-dd for a date input, in local time. */
function dateInputValue(d: Date) {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function ExpiryPanel({
  m,
  onChanged,
}: {
  m: SemanticMemory;
  onChanged: (next: SemanticMemory) => void;
}) {
  const tomorrow = presetDate({ days: 1 });
  const [date, setDate] = useState(dateInputValue(presetDate({ months: 1 })));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function apply(when: Date | null) {
    setBusy(true);
    setError(null);
    try {
      const r = await setMemoryExpiry(m.id, when ? when.toISOString() : null);
      onChanged({ ...m, expires_at: r.expires_at, expiry_source: r.expiry_source });
    } catch (e) {
      setError(humanize(e, "Couldn't save that. Try again."));
    } finally {
      setBusy(false);
    }
  }

  async function toggleQuiet() {
    // Flip at once and undo on failure, so the checkbox answers the click.
    const next = !m.no_resurface;
    onChanged({ ...m, no_resurface: next });
    setError(null);
    try {
      await setMemoryResurface(m.id, next);
    } catch {
      onChanged({ ...m, no_resurface: !next });
      setError("Couldn't save that. Try again.");
    }
  }

  const opt =
    "rounded-full border border-border-soft px-3 py-1 text-[12px] text-muted transition-colors hover:border-border hover:text-foreground disabled:opacity-40";

  return (
    <div className="mt-4 rounded-xl border border-border-soft bg-void p-4">
      <p className="text-[13px] text-foreground">Forget this on a date</p>
      <p className="mt-1 text-[12px] leading-relaxed text-muted">
        On that day Ember deletes it for good, with its older versions and anything summarised from it. The chat it came
        from is kept.
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-1.5">
        {EXPIRY_PRESETS.map((p) => (
          <button key={p.label} type="button" disabled={busy} onClick={() => apply(presetDate(p))} className={opt}>
            {p.label}
          </button>
        ))}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <input
          type="date"
          value={date}
          min={dateInputValue(tomorrow)}
          onChange={(e) => setDate(e.target.value)}
          aria-label="Forget on date"
          className="rounded-lg border border-border-soft bg-surface px-2 py-1 text-[12px] text-foreground focus:outline-none focus:ring-1 focus:ring-foreground/30"
        />
        <button
          type="button"
          disabled={busy || !date}
          // Local midnight at the start of the chosen day.
          onClick={() => apply(new Date(`${date}T00:00:00`))}
          className={opt}
        >
          set date
        </button>
        {m.expires_at && (
          <button type="button" disabled={busy} onClick={() => apply(null)} className={opt}>
            keep it
          </button>
        )}
      </div>
      {m.expires_at && m.expiry_source && (
        <p className="mt-2 text-[12px] text-faint">{EXPIRY_SOURCE_LABEL[m.expiry_source]}</p>
      )}
      <label className="mt-4 flex cursor-pointer items-start gap-2 border-t border-border-soft pt-3 text-[13px] text-foreground">
        <input
          type="checkbox"
          checked={!!m.no_resurface}
          disabled={busy}
          onChange={toggleQuiet}
          className="mt-0.5 accent-foreground"
        />
        <span>
          Never bring this up on its own
          <span className="block text-[12px] text-muted">
            Ember still uses it when you ask, but won&apos;t mention it in reminders or the daily brief.
          </span>
        </span>
      </label>
      {error && (
        <p role="alert" className="mt-2 text-[12px] text-foreground">
          {error}
        </p>
      )}
    </div>
  );
}

function time(ts: string | null) {
  const t = ts ? new Date(ts).getTime() : NaN;
  return Number.isNaN(t) ? 0 : t;
}

function StrengthMeter({ value }: { value: number }) {
  const pct = Math.round(Math.max(0, Math.min(1, value)) * 100);
  return (
    <span className="flex items-center gap-2" title={`Confidence ${pct}%`}>
      <span className="h-1 w-12 overflow-hidden rounded-full bg-raised" aria-hidden>
        <span className="block h-1 rounded-full bg-muted" style={{ width: `${pct}%` }} />
      </span>
      <span className="sr-only">Confidence {pct}%</span>
    </span>
  );
}

function FactCard({
  m,
  onChanged,
  onRemoved,
}: {
  m: SemanticMemory;
  onChanged: (oldId: string, next: SemanticMemory) => void;
  onRemoved: (id: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(m.fact);
  const [busy, setBusy] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const [showExpiry, setShowExpiry] = useState(false);
  const validity = validityOf(m);
  const forgets = expiryLabel(m.expires_at);

  async function save() {
    const t = text.trim();
    if (!t) return;
    setBusy(true);
    try {
      const { id } = await correctMemory(m.id, t);
      // A correction is stored as a new version, so the id moves with it.
      onChanged(m.id, { ...m, id: id || m.id, fact: t });
      setEditing(false);
    } catch {
      /* stay in edit mode so the user can retry */
    } finally {
      setBusy(false);
    }
  }

  async function togglePin() {
    setBusy(true);
    try {
      await pinMemory(m.id, !m.pinned);
      onChanged(m.id, { ...m, pinned: !m.pinned });
    } catch {
      /* unchanged */
    } finally {
      setBusy(false);
    }
  }

  async function forget() {
    const ok = await confirmAction({
      title: "Forget this memory?",
      body: "Ember stops knowing it, everywhere. This can't be undone.",
      confirmLabel: "Forget",
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await deleteMemoryFact(m.id);
      onRemoved(m.id);
    } catch (e) {
      toastError(e, "Couldn't forget that memory. Try again.");
      setBusy(false);
    }
  }

  const action =
    "font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground focus-visible:text-foreground focus-visible:outline-none disabled:opacity-40";

  return (
    <article className="flex flex-col rounded-2xl border border-border-soft bg-surface p-5 transition-colors hover:border-border">
      <div className="flex items-center justify-between gap-3">
        <span className="truncate font-mono text-[11px] uppercase tracking-widest text-faint">
          {m.category || m.entity || "Memory"}
        </span>
        <StrengthMeter value={m.confidence ?? 1} />
      </div>

      {editing ? (
        <div className="mt-4">
          <textarea
            autoFocus
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={3}
            aria-label="Edit memory"
            className="w-full resize-none rounded-lg border border-border-soft bg-void px-3 py-2 text-[15px] leading-relaxed text-foreground focus:outline-none focus:ring-1 focus:ring-foreground/30"
          />
          <div className="mt-2 flex items-center gap-4">
            <button type="button" disabled={busy} onClick={save} className={action}>
              {busy ? "saving" : "save"}
            </button>
            <button
              type="button"
              onClick={() => {
                setEditing(false);
                setText(m.fact);
              }}
              className={action}
            >
              cancel
            </button>
          </div>
        </div>
      ) : (
        <p className="mt-4 text-[15px] leading-relaxed text-foreground">{m.fact}</p>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-1.5">
        {m.pinned && (
          <span className="rounded-full border border-border px-2 py-0.5 font-mono text-[10px] uppercase tracking-widest text-foreground">
            pinned
          </span>
        )}
        {m.durability && (
          <span
            title={DURABILITY_HELP[m.durability]}
            className="rounded-full border border-border-soft px-2 py-0.5 font-mono text-[10px] uppercase tracking-widest text-muted"
          >
            {DURABILITY_LABEL[m.durability]}
          </span>
        )}
        {validity.state === "until" && (
          <span className="rounded-full border border-border-soft px-2 py-0.5 font-mono text-[10px] tracking-wide text-muted">
            true until {shortDate(validity.date)}
          </span>
        )}
        {validity.state === "ended" && (
          <span className="rounded-full border border-border-soft px-2 py-0.5 font-mono text-[10px] tracking-wide text-faint">
            ended {shortDate(validity.date)}
          </span>
        )}
        {forgets && (
          <span
            title={m.expiry_source ? EXPIRY_SOURCE_LABEL[m.expiry_source] : undefined}
            className="rounded-full border border-border px-2 py-0.5 font-mono text-[10px] tracking-wide text-foreground"
          >
            {forgets}
          </span>
        )}
        {m.no_resurface && (
          <span
            title="Ember won't bring this up on its own."
            className="rounded-full border border-border-soft px-2 py-0.5 font-mono text-[10px] tracking-wide text-muted"
          >
            kept quiet
          </span>
        )}
      </div>

      {showExpiry && <ExpiryPanel m={m} onChanged={(next) => onChanged(m.id, next)} />}
      {showHistory && <FactHistory factId={m.id} />}

      <div className="mt-auto pt-4">
        <p className="font-mono text-[11px] text-faint">
          learned {shortDate(m.timestamp)}
          {learnedViaApp(m.learned_via) && <>{" · "}via {learnedViaApp(m.learned_via)}</>}
          {m.session_id && (
            <>
              {" · "}
              <Link
                href={`/reflect?chat=${encodeURIComponent(m.session_id)}`}
                className="underline-offset-4 hover:text-muted hover:underline"
              >
                source chat
              </Link>
            </>
          )}
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-4 border-t border-border-soft pt-3">
          <button type="button" disabled={busy} onClick={() => setEditing((v) => !v)} className={action}>
            {editing ? "cancel" : "edit"}
          </button>
          <button type="button" onClick={() => setShowHistory((v) => !v)} className={action}>
            {showHistory ? "hide history" : "history"}
          </button>
          <button type="button" disabled={busy} onClick={togglePin} className={action}>
            {m.pinned ? "unpin" : "pin"}
          </button>
          <button
            type="button"
            onClick={() => setShowExpiry((v) => !v)}
            aria-expanded={showExpiry}
            className={action}
          >
            {showExpiry ? "done" : "expire"}
          </button>
          <button type="button" disabled={busy} onClick={forget} className={`${action} ml-auto`}>
            forget
          </button>
        </div>
      </div>
    </article>
  );
}

export default function FactsPage() {
  const [memories, setMemories] = useState<SemanticMemory[] | null>(null);
  const [stats, setStats] = useState<MemoryStats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reflection, setReflection] = useState<WeeklyReflection | null>(null);
  const [reflectionOpen, setReflectionOpen] = useState(false);
  const [pendingChanges, setPendingChanges] = useState(0);
  const [fadingCount, setFadingCount] = useState(0);

  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [category, setCategory] = useState("");
  const [sort, setSort] = useState<Sort>("strongest");

  useEffect(() => {
    // The command palette links here with ?q= to show a search.
    const params = new URLSearchParams(window.location.search);
    const q = params.get("q");
    const s = params.get("sort");
    // Read after mount: the server render has no URL to read it from.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (q) setQuery(q);
    if (s === "newest" || s === "oldest" || s === "strongest") setSort(s);

    let alive = true;
    Promise.all([getSemanticMemories(), getMemoryStats().catch(() => null)])
      .then(([mems, st]) => {
        if (!alive) return;
        setMemories(mems);
        setStats(st);
      })
      .catch((e) => alive && setError(humanize(e, "Couldn't load your memories. Try again in a moment.")));
    // Secondary surfaces: the page works without any of them.
    getLatestReflection().then((r) => alive && setReflection(r.reflection)).catch(() => {});
    getRevisions().then((r) => alive && setPendingChanges(r.length)).catch(() => {});
    getFadingMemories().then((f) => alive && setFadingCount(f.length)).catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  const categories = useMemo(
    () => Array.from(new Set((memories ?? []).map((m) => m.category).filter(Boolean))).sort(),
    [memories]
  );

  const shown = useMemo(() => {
    if (!memories) return [];
    const q = query.trim().toLowerCase();
    const now = new Date();
    const list = memories.filter((m) => {
      if (q && !`${m.fact} ${m.category} ${m.entity}`.toLowerCase().includes(q)) return false;
      if (category && m.category !== category) return false;
      if (filter === "pinned") return m.pinned;
      if (filter === "ended") return validityOf(m, now).state === "ended";
      if (filter === "expiring") return !!m.expires_at;
      if (filter !== "all") return m.durability === filter;
      return true;
    });
    return list.sort((a, b) => {
      // Soonest to go first, whatever the sort, when looking at what goes.
      if (filter === "expiring") return time(a.expires_at ?? null) - time(b.expires_at ?? null);
      if (sort === "newest") return time(b.timestamp) - time(a.timestamp);
      if (sort === "oldest") return time(a.timestamp) - time(b.timestamp);
      if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
      return (b.confidence ?? 1) - (a.confidence ?? 1);
    });
  }, [memories, query, filter, category, sort]);

  function replaceMemory(oldId: string, next: SemanticMemory) {
    setMemories((prev) => prev && prev.map((m) => (m.id === oldId ? next : m)));
  }

  function removeMemory(id: string) {
    setMemories((prev) => prev && prev.filter((m) => m.id !== id));
  }

  const expiringSoon = useMemo(
    () =>
      (memories ?? []).filter((m) => {
        const d = daysUntil(m.expires_at);
        return d !== null && d <= EXPIRING_SOON_DAYS;
      }).length,
    [memories]
  );

  const chip = "rounded-full border px-3 py-1 text-[12px] transition-colors";

  return (
    <div>
      {stats && (
        <div className="flex flex-wrap gap-2 font-mono text-[11px] text-muted">
          <span className="rounded-full border border-border-soft px-3 py-1">{stats.semantic_count} facts</span>
          <span className="rounded-full border border-border-soft px-3 py-1">{stats.procedural_count} workflows</span>
          {stats.revised_count ? (
            <span className="rounded-full border border-border-soft px-3 py-1">{stats.revised_count} revised</span>
          ) : null}
          {stats.avg_confidence != null && (
            <span className="rounded-full border border-border-soft px-3 py-1">
              avg confidence {(stats.avg_confidence * 100).toFixed(0)}%
            </span>
          )}
        </div>
      )}

      {(pendingChanges > 0 || fadingCount > 0 || expiringSoon > 0) && (
        <div className="mt-5 grid gap-3 sm:grid-cols-2">
          {pendingChanges > 0 && (
            <Link
              href="/memory/changes"
              className="rounded-2xl border border-border bg-surface px-5 py-4 transition-colors hover:bg-raised"
            >
              <p className="flex items-center gap-2 text-[14px] text-foreground">
                <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden />
                {pendingChanges === 1 ? "1 change needs your review" : `${pendingChanges} changes need your review`}
              </p>
              <p className="mt-1 text-[13px] text-muted">Ember went with the newer version. Check it got it right.</p>
            </Link>
          )}
          {fadingCount > 0 && (
            <Link
              href="/memory/fading"
              className="rounded-2xl border border-border-soft bg-surface px-5 py-4 transition-colors hover:bg-raised"
            >
              <p className="text-[14px] text-foreground">
                {fadingCount === 1 ? "1 memory is fading" : `${fadingCount} memories are fading`}
              </p>
              <p className="mt-1 text-[13px] text-muted">Keep the ones that still matter.</p>
            </Link>
          )}
          {expiringSoon > 0 && (
            <button
              type="button"
              onClick={() => setFilter("expiring")}
              className="rounded-2xl border border-border-soft bg-surface px-5 py-4 text-left transition-colors hover:bg-raised"
            >
              <p className="text-[14px] text-foreground">
                {expiringSoon === 1
                  ? "1 memory will be forgotten soon"
                  : `${expiringSoon} memories will be forgotten soon`}
              </p>
              <p className="mt-1 text-[13px] text-muted">In the next {EXPIRING_SOON_DAYS} days. Keep any you still want.</p>
            </button>
          )}
        </div>
      )}

      {reflection && (
        <div className="mt-5 rounded-2xl border border-border-soft bg-surface p-5">
          <button
            type="button"
            onClick={() => setReflectionOpen((v) => !v)}
            aria-expanded={reflectionOpen}
            className="flex w-full items-start justify-between gap-4 text-left"
          >
            <div className="min-w-0">
              <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-faint">This week</p>
              <p
                className={`mt-2 max-w-3xl text-[15px] leading-relaxed text-foreground ${
                  reflectionOpen ? "" : "truncate"
                }`}
              >
                {reflection.summary}
              </p>
            </div>
            <span className="shrink-0 font-mono text-[11px] uppercase tracking-widest text-faint">
              {reflectionOpen ? "less" : "more"}
            </span>
          </button>
        </div>
      )}

      {/* Toolbar */}
      <div className="mt-8 flex flex-col gap-3 lg:flex-row lg:items-center">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search memories"
          aria-label="Search memories"
          className="w-full rounded-xl border border-border-soft bg-surface px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30 lg:max-w-xs"
        />
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter">
          {FILTERS.map((f) => (
            <button
              key={f.key}
              type="button"
              aria-pressed={filter === f.key}
              onClick={() => setFilter(f.key)}
              className={`${chip} ${
                filter === f.key
                  ? "border-foreground bg-foreground text-void"
                  : "border-border-soft text-muted hover:text-foreground"
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
        <div className="flex gap-2 lg:ml-auto">
          {categories.length > 1 && (
            <select
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              aria-label="Category"
              className="rounded-xl border border-border-soft bg-surface px-3 py-2 text-[13px] text-muted focus:outline-none"
            >
              <option value="">All categories</option>
              {categories.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          )}
          <select
            value={sort}
            onChange={(e) => setSort(e.target.value as Sort)}
            aria-label="Sort"
            className="rounded-xl border border-border-soft bg-surface px-3 py-2 text-[13px] text-muted focus:outline-none"
          >
            <option value="strongest">Strongest first</option>
            <option value="newest">Newest first</option>
            <option value="oldest">Oldest first</option>
          </select>
        </div>
      </div>

      {error && (
        <div className="mt-8 rounded-2xl border border-border bg-surface p-6 text-sm text-muted">{error}</div>
      )}

      {!error && memories === null && (
        <div className="mt-8 grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-busy="true" aria-label="Loading memories">
          {[0, 1, 2, 3, 4, 5].map((i) => (
            <div key={i} className="h-44 rounded-2xl border border-border-soft bg-surface" />
          ))}
        </div>
      )}

      {!error && memories?.length === 0 && (
        <div className="mt-8 rounded-2xl border border-border-soft bg-surface p-8 text-muted">
          No memories yet.{" "}
          <Link href="/reflect" className="text-foreground underline-offset-4 hover:underline">
            Start a chat
          </Link>{" "}
          and tell Ember something. It keeps what matters.
        </div>
      )}

      {memories && memories.length > 0 && (
        <>
          <p className="mt-6 font-mono text-[11px] text-faint">
            {shown.length === memories.length ? `${memories.length} memories` : `${shown.length} of ${memories.length} memories`}
          </p>
          {shown.length === 0 ? (
            <p className="mt-6 text-[14px] text-muted">Nothing matches. Try another search or filter.</p>
          ) : (
            <div className="mt-3 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {shown.map((m) => (
                <FactCard key={m.id} m={m} onChanged={replaceMemory} onRemoved={removeMemory} />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
