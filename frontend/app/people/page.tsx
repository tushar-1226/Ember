"use client";

/**
 * The people in the user's life, as Ember has heard about them: who they are
 * to the user, what's known, birthdays, open promises, and who hasn't come
 * up in a while, so drifting apart gets noticed before it happens.
 */

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { AppPage } from "@/components/app-page";
import { getPeople, scanPeople, type PersonSummary } from "@/lib/api";
import { birthdayLabel, sinceLabel } from "@/lib/people";
import { humanize } from "@/lib/errors";

type Filter = "all" | "drifting" | "birthdays";

export default function PeoplePage() {
  const [people, setPeople] = useState<PersonSummary[] | null>(null);
  const [unclassified, setUnclassified] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [scanning, setScanning] = useState(false);
  const [scanNote, setScanNote] = useState<string | null>(null);

  function load() {
    return getPeople()
      .then((r) => {
        setPeople(r.people);
        setUnclassified(r.unclassified);
      })
      .catch(() => setError("Couldn't load the people Ember knows about."));
  }

  useEffect(() => {
    load();
  }, []);

  async function scan() {
    setScanning(true);
    setScanNote(null);
    try {
      const r = await scanPeople();
      setScanNote(
        r.person
          ? `Found ${r.person} ${r.person === 1 ? "memory" : "memories"} about other people.`
          : "No other people in your older memories."
      );
      await load();
    } catch (e) {
      setScanNote(humanize(e, "Couldn't sort older memories."));
    } finally {
      setScanning(false);
    }
  }

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (people ?? []).filter((p) => {
      if (q && !`${p.name} ${p.relation ?? ""} ${p.facts_preview.join(" ")}`.toLowerCase().includes(q)) return false;
      if (filter === "drifting") return p.drifting;
      if (filter === "birthdays") return !!p.birthday && p.birthday.days_until <= 30;
      return true;
    });
  }, [people, query, filter]);

  const drifting = (people ?? []).filter((p) => p.drifting).length;

  return (
    <AppPage eyebrow="People" title="The people in your life" width="max-w-5xl">
      <p className="max-w-2xl text-[14px] text-muted">
        Everyone you&apos;ve told Ember about. It keeps what you share about them, so you remember the details that
        matter, and notices when someone hasn&apos;t come up in a while.
      </p>

      {unclassified > 0 && (
        <div className="mt-6 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-surface px-5 py-4">
          <p className="text-[14px] text-foreground">
            {unclassified} older {unclassified === 1 ? "subject hasn't" : "subjects haven't"} been sorted into people and
            things yet.
          </p>
          <button
            type="button"
            disabled={scanning}
            onClick={scan}
            className="rounded-full bg-foreground px-3.5 py-1.5 text-[12px] font-medium text-void disabled:opacity-40"
          >
            {scanning ? "Sorting" : "Find the people"}
          </button>
        </div>
      )}
      {scanNote && <p role="status" className="mt-3 text-[13px] text-muted">{scanNote}</p>}

      <div className="mt-6 flex flex-col gap-3 sm:flex-row sm:items-center">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search people"
          aria-label="Search people"
          className="w-full rounded-xl border border-border-soft bg-surface px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30 sm:max-w-xs"
        />
        <div className="flex gap-1.5" role="group" aria-label="Filter">
          {(
            [
              ["all", "All"],
              ["drifting", drifting ? `Drifting (${drifting})` : "Drifting"],
              ["birthdays", "Birthdays soon"],
            ] as [Filter, string][]
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              aria-pressed={filter === key}
              onClick={() => setFilter(key)}
              className={`rounded-full border px-3 py-1 text-[12px] transition-colors ${
                filter === key ? "border-foreground bg-foreground text-void" : "border-border-soft text-muted hover:text-foreground"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {error && <p className="mt-6 text-[14px] text-muted">{error}</p>}
      {!error && people === null && (
        <div className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-busy="true" aria-label="Loading people">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-40 rounded-2xl border border-border-soft bg-surface" />
          ))}
        </div>
      )}
      {people?.length === 0 && (
        <div className="mt-6 rounded-2xl border border-border-soft bg-surface p-8">
          <p className="text-foreground">No one yet.</p>
          <p className="mt-2 text-[14px] text-muted">
            Mention someone in a chat, like &ldquo;my sister Riya just moved to Pune&rdquo;, and they&apos;ll show up here.
          </p>
        </div>
      )}
      {people && people.length > 0 && shown.length === 0 && (
        <p className="mt-6 text-[14px] text-muted">No one matches.</p>
      )}

      <div className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {shown.map((p) => (
          <Link
            key={p.key}
            href={`/people/${encodeURIComponent(p.key)}`}
            className="flex flex-col rounded-2xl border border-border-soft bg-surface p-5 transition-colors hover:border-border"
          >
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="truncate text-[16px] font-medium text-foreground">{p.name}</p>
                {p.relation && <p className="text-[13px] text-muted">{p.relation}</p>}
              </div>
              <span
                aria-hidden
                className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-raised text-[13px] font-medium text-foreground"
              >
                {p.name.slice(0, 1).toUpperCase()}
              </span>
            </div>
            <ul className="mt-3 space-y-1 text-[13px] text-muted">
              {p.facts_preview.slice(0, 2).map((f) => (
                <li key={f} className="line-clamp-2">
                  {f}
                </li>
              ))}
            </ul>
            <div className="mt-auto flex flex-wrap gap-x-3 gap-y-1 pt-4 font-mono text-[11px] text-faint">
              <span className={p.drifting ? "text-foreground" : ""}>
                {p.drifting && <span className="mr-1.5 inline-block h-1.5 w-1.5 rounded-full bg-accent align-middle" aria-hidden />}
                {sinceLabel(p.days_since_mentioned)}
              </span>
              {p.birthday && p.birthday.days_until <= 30 && (
                <span className="text-foreground">{birthdayLabel(p.birthday)}</span>
              )}
              {p.open_commitments.length > 0 && (
                <span>
                  {p.open_commitments.length} open {p.open_commitments.length === 1 ? "promise" : "promises"}
                </span>
              )}
              <span>
                {p.fact_count} {p.fact_count === 1 ? "memory" : "memories"}
              </span>
            </div>
          </Link>
        ))}
      </div>
    </AppPage>
  );
}
