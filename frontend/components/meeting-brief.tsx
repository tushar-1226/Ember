"use client";

/**
 * A meeting brief: who is in the meeting and what Ember knows about each of
 * them, the note from last time, and a place for the user's own note after.
 * Built by the server (backend/agent/meeting_brief.py); a name the calendar
 * can't pin to one person is shown with a question mark, never guessed.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { getMeetingBrief, saveMeetingNote, type BriefPerson, type MeetingBrief } from "@/lib/api";
import { parseUtc, shortDate } from "@/lib/memory-format";

function lastCameUp(days: number | null | undefined) {
  if (days == null) return null;
  if (days <= 0) return "came up today";
  if (days === 1) return "came up yesterday";
  return `last came up ${days} days ago`;
}

function Person({ p }: { p: BriefPerson }) {
  if (!p.key) {
    return (
      <li className="rounded-xl border border-border-soft px-4 py-3">
        <p className="text-[14px] text-foreground">
          {p.name}
          {p.match === "ambiguous" && "?"}
        </p>
        <p className="mt-0.5 text-[12px] text-muted">
          {p.match === "ambiguous"
            ? `Could be ${p.candidates.join(" or ")}. Ember isn't sure which, so it shows nothing about either.`
            : "Ember doesn't know them yet."}
        </p>
      </li>
    );
  }
  const came = lastCameUp(p.days_since_mentioned);
  return (
    <li className="rounded-xl border border-border-soft px-4 py-3">
      <p className="flex flex-wrap items-baseline gap-x-2 text-[14px]">
        <Link href={`/people/${encodeURIComponent(p.key)}`} className="text-foreground underline-offset-4 hover:underline">
          {p.name}
        </Link>
        {p.relation && <span className="text-muted">{p.relation}</span>}
        {came && <span className="font-mono text-[11px] text-faint">{came}</span>}
      </p>
      {p.birthday && (
        <p className="mt-1 text-[13px] text-foreground">
          Birthday {p.birthday.days_until === 0 ? "today" : `in ${p.birthday.days_until} days`}
        </p>
      )}
      {!!p.open_commitments?.length && (
        <div className="mt-2">
          <p className="font-mono text-[10px] uppercase tracking-widest text-faint">You said you would</p>
          <ul className="mt-1 space-y-0.5 text-[13px] text-foreground">
            {p.open_commitments.map((c) => (
              <li key={c.id}>{c.description}</li>
            ))}
          </ul>
        </div>
      )}
      {!!p.decisions?.length && (
        <div className="mt-2">
          <p className="font-mono text-[10px] uppercase tracking-widest text-faint">Open decisions</p>
          <ul className="mt-1 space-y-0.5 text-[13px] text-foreground">
            {p.decisions.map((d) => (
              <li key={d.id}>
                <Link href="/decisions" className="underline-offset-4 hover:underline">
                  {d.title}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      )}
      {!!p.facts?.length && (
        <ul className="mt-2 space-y-0.5 text-[13px] text-muted">
          {p.facts.map((f) => (
            <li key={f}>{f}</li>
          ))}
        </ul>
      )}
    </li>
  );
}

export function MeetingBriefPanel({ briefKey, onClose }: { briefKey: string; onClose?: () => void }) {
  const [brief, setBrief] = useState<MeetingBrief | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    getMeetingBrief(briefKey)
      .then((b) => {
        if (!alive) return;
        setBrief(b);
        setNote(b.note ?? "");
      })
      .catch(() => alive && setError("Couldn't load this meeting. It may have been removed from your calendar."));
    return () => {
      alive = false;
    };
  }, [briefKey]);

  async function save() {
    if (!brief) return;
    setSaving(true);
    setSaved(null);
    try {
      const r = await saveMeetingNote(brief.key, note);
      setBrief({ ...brief, note: r.note, noted_at: r.noted_at });
      setSaved(r.note ? "Saved. Ember will keep what matters from it, and show it next time." : "Note removed.");
    } catch {
      setSaved("Couldn't save that. Try again.");
    } finally {
      setSaving(false);
    }
  }

  const known = brief?.people.filter((p) => p.key) ?? [];
  const day = brief?.start_local ? new Date(brief.start_local) : null;

  return (
    <section aria-label="Meeting brief" className="rounded-2xl border border-border bg-surface p-5">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">Meeting brief</p>
          <h2 className="mt-1 text-[17px] text-foreground">{brief?.title ?? (error ? "Meeting" : "Loading")}</h2>
          {brief && (
            <p className="mt-0.5 text-[13px] text-muted">
              {day && `${day.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" })}`}
              {brief.time && ` at ${brief.time}`}
              {brief.location && ` · ${brief.location}`}
            </p>
          )}
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 font-mono text-[11px] uppercase tracking-widest text-faint hover:text-foreground"
          >
            close
          </button>
        )}
      </div>

      {error && <p className="mt-4 text-[14px] text-muted">{error}</p>}
      {!brief && !error && <div className="mt-4 h-24 rounded-xl bg-raised" aria-busy="true" />}

      {brief && (
        <>
          {brief.summary && <p className="mt-4 max-w-2xl text-[15px] leading-relaxed text-foreground">{brief.summary}</p>}

          {brief.people.length > 0 ? (
            <ul className="mt-4 space-y-2">
              {brief.people.map((p, i) => (
                <Person key={p.key ?? `${p.name}-${i}`} p={p} />
              ))}
            </ul>
          ) : (
            <p className="mt-4 text-[13px] text-muted">
              No one is invited on the calendar, and no one Ember knows is named in the title.
            </p>
          )}
          {brief.people.length > 0 && known.length === 0 && (
            <p className="mt-2 text-[12px] text-faint">
              Tell Ember about the people you meet and their briefs fill in.
            </p>
          )}

          {brief.last_time && (
            <div className="mt-4 rounded-xl border border-border-soft px-4 py-3">
              <p className="font-mono text-[10px] uppercase tracking-widest text-faint">
                Last time{brief.last_time.date ? `, ${shortDate(parseUtc(brief.last_time.date)?.toISOString())}` : ""}
              </p>
              <p className="mt-1 text-[14px] text-foreground">{brief.last_time.note}</p>
            </div>
          )}

          <div className="mt-5 border-t border-border-soft pt-4">
            <label htmlFor={`note-${brief.key}`} className="text-[14px] text-foreground">
              {brief.ended ? "How did it go? Anything to remember?" : "Notes for this meeting"}
            </label>
            <textarea
              id={`note-${brief.key}`}
              value={note}
              onChange={(e) => {
                setNote(e.target.value);
                setSaved(null);
              }}
              rows={3}
              maxLength={2000}
              placeholder={brief.ended ? "What was decided, what you promised, what to bring up next time" : ""}
              className="mt-2 w-full resize-y rounded-xl border border-border-soft bg-void px-3 py-2 text-[14px] leading-relaxed text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30"
            />
            <div className="mt-2 flex flex-wrap items-center gap-3">
              <button
                type="button"
                disabled={saving || note.trim() === (brief.note ?? "")}
                onClick={save}
                className="rounded-full bg-foreground px-3 py-1 text-[12px] font-medium text-void disabled:opacity-30"
              >
                {saving ? "Saving" : "Save note"}
              </button>
              {saved && (
                <p role="status" className="text-[12px] text-muted">
                  {saved}
                </p>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
