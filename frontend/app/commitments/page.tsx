"use client";

/**
 * Everything the user said they'd do, in one place. Ember picks commitments up
 * from chat on its own ("I'll send Riya the invoice Friday"); this page is
 * where they can also be added by hand, rescheduled, closed, or brought back.
 */

import { useEffect, useMemo, useState } from "react";
import { AppPage } from "@/components/app-page";
import { CommitmentRow } from "@/components/commitment-row";
import { createLoop, getLoops, type OpenLoop } from "@/lib/api";
import { dueGroup, duePresets, endOfLocalDay, notifyLoopsChanged, type DueGroup } from "@/lib/commitments";
import { humanize } from "@/lib/errors";

const GROUPS: { key: DueGroup; label: string }[] = [
  { key: "overdue", label: "Overdue" },
  { key: "today", label: "Today" },
  { key: "week", label: "This week" },
  { key: "later", label: "Later" },
  { key: "undated", label: "No date" },
];

function AddCommitment({ onAdded }: { onAdded: (l: OpenLoop) => void }) {
  const [text, setText] = useState("");
  const [due, setDue] = useState<{ label: string; date: Date } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const t = text.trim();
    if (!t || busy) return;
    setBusy(true);
    setError(null);
    try {
      onAdded(await createLoop(t, due ? due.date.toISOString() : null));
      notifyLoopsChanged();
      setText("");
      setDue(null);
    } catch (err) {
      setError(humanize(err, "Couldn't add that."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="rounded-2xl border border-border-soft bg-surface p-4">
      <div className="flex gap-2">
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Something you said you'd do, e.g. Send Riya the invoice"
          aria-label="New commitment"
          maxLength={500}
          className="w-full rounded-xl border border-border-soft bg-void px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30"
        />
        <button
          type="submit"
          disabled={!text.trim() || busy}
          className="shrink-0 rounded-xl bg-foreground px-4 py-2.5 text-[13px] font-medium text-void disabled:opacity-30"
        >
          Add
        </button>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-1.5" role="group" aria-label="Due date">
        <span className="mr-1 font-mono text-[11px] text-faint">due</span>
        {[{ label: "No date", date: null as Date | null }, ...duePresets()].map((p) => {
          const active = p.date ? due?.label === p.label : due === null;
          return (
            <button
              key={p.label}
              type="button"
              aria-pressed={active}
              onClick={() => setDue(p.date ? { label: p.label, date: p.date } : null)}
              className={`rounded-full border px-2.5 py-0.5 text-[12px] transition-colors ${
                active ? "border-foreground bg-foreground text-void" : "border-border-soft text-muted hover:text-foreground"
              }`}
            >
              {p.label}
            </button>
          );
        })}
        <input
          type="date"
          aria-label="Pick a due date"
          onChange={(e) => {
            if (!e.target.value) return;
            const [y, m, d] = e.target.value.split("-").map(Number);
            const date = endOfLocalDay(new Date(y, m - 1, d));
            setDue({ label: date.toLocaleDateString(undefined, { day: "numeric", month: "short" }), date });
          }}
          className="rounded-full border border-border-soft bg-void px-2.5 py-0.5 font-mono text-[11px] text-muted"
        />
        {due && !duePresets().some((p) => p.label === due.label) && (
          <span className="font-mono text-[11px] text-foreground">{due.label}</span>
        )}
      </div>
      {error && <p className="mt-2 text-[13px] text-muted">{error}</p>}
    </form>
  );
}

export default function CommitmentsPage() {
  const [tab, setTab] = useState<"open" | "closed">("open");
  const [open, setOpen] = useState<OpenLoop[] | null>(null);
  const [closed, setClosed] = useState<OpenLoop[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getLoops("open")
      .then(setOpen)
      .catch(() => setError("Couldn't load your commitments."));
  }, []);

  useEffect(() => {
    if (tab !== "closed" || closed !== null) return;
    getLoops("closed")
      .then(setClosed)
      .catch(() => setError("Couldn't load finished commitments."));
  }, [tab, closed]);

  const grouped = useMemo(() => {
    const now = new Date();
    const map = new Map<DueGroup, OpenLoop[]>();
    for (const l of open ?? []) {
      const g = dueGroup(l, now);
      map.set(g, [...(map.get(g) ?? []), l]);
    }
    for (const list of map.values()) {
      list.sort((a, b) => (a.due_at && b.due_at ? a.due_at.localeCompare(b.due_at) : 0));
    }
    return map;
  }, [open]);

  const update = (l: OpenLoop) => setOpen((prev) => prev && prev.map((x) => (x.id === l.id ? l : x)));
  const removeOpen = (id: string) => {
    setOpen((prev) => prev && prev.filter((x) => x.id !== id));
    setClosed(null); // refetch the history next time it's shown
  };
  const removeClosed = (id: string) => {
    setClosed((prev) => prev && prev.filter((x) => x.id !== id));
    getLoops("open").then(setOpen).catch(() => {});
  };

  const tabButton = (key: "open" | "closed", label: string) => (
    <button
      type="button"
      aria-pressed={tab === key}
      onClick={() => setTab(key)}
      className={`-mb-px border-b-2 px-3.5 py-2.5 text-[13px] transition-colors ${
        tab === key ? "border-foreground text-foreground" : "border-transparent text-muted hover:text-foreground"
      }`}
    >
      {label}
    </button>
  );

  return (
    <AppPage eyebrow="Commitments" title="What you said you'd do">
      <p className="max-w-2xl text-[14px] text-muted">
        Ember notices promises in your chats, like &ldquo;I&apos;ll send the invoice Friday&rdquo;, and keeps them here
        until they&apos;re done. You can add your own too.
      </p>

      <div className="mt-6">
        <AddCommitment onAdded={(l) => setOpen((prev) => [...(prev ?? []), l])} />
      </div>

      <div className="mt-8 flex gap-1 border-b border-border-soft">
        {tabButton("open", open ? `Open (${open.length})` : "Open")}
        {tabButton("closed", "Done and dropped")}
      </div>

      {error && <p className="mt-6 text-[14px] text-muted">{error}</p>}

      {tab === "open" && !error && (
        <div className="mt-6">
          {open === null && <p className="font-mono text-[12px] text-faint">Loading</p>}
          {open?.length === 0 && (
            <div className="rounded-2xl border border-border-soft bg-surface p-8">
              <p className="text-foreground">Nothing open.</p>
              <p className="mt-2 text-[14px] text-muted">
                When you tell Ember you&apos;ll do something, it shows up here.
              </p>
            </div>
          )}
          <div className="space-y-8">
            {GROUPS.filter((g) => grouped.get(g.key)?.length).map((g) => (
              <section key={g.key} aria-labelledby={`group-${g.key}`}>
                <h2 id={`group-${g.key}`} className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">
                  {g.label} · {grouped.get(g.key)!.length}
                </h2>
                <ul className="mt-3 space-y-2">
                  {grouped.get(g.key)!.map((l) => (
                    <CommitmentRow key={l.id} loop={l} onUpdated={update} onRemoved={removeOpen} />
                  ))}
                </ul>
              </section>
            ))}
          </div>
        </div>
      )}

      {tab === "closed" && !error && (
        <div className="mt-6">
          {closed === null && <p className="font-mono text-[12px] text-faint">Loading</p>}
          {closed?.length === 0 && <p className="text-[14px] text-muted">Nothing finished yet.</p>}
          <ul className="space-y-2">
            {closed?.map((l) => (
              <CommitmentRow key={l.id} loop={l} onUpdated={() => {}} onRemoved={removeClosed} />
            ))}
          </ul>
        </div>
      )}
    </AppPage>
  );
}
