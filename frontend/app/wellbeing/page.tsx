"use client";

/**
 * Wellbeing: a ten-second daily check-in and the patterns in it. Check-ins
 * never go into chats; the only model that sees them is the weekly
 * reflection's, and only while the toggle at the bottom allows it.
 */

import { useEffect, useMemo, useState } from "react";
import { AppPage } from "@/components/app-page";
import { confirmAction, toastError } from "@/components/feedback";
import { humanize } from "@/lib/errors";
import {
  deleteCheckin,
  getWellbeing,
  localDay,
  saveCheckin,
  savePrivacySettings,
  type Checkin,
  type WeekSummary,
  type WellbeingOverview,
} from "@/lib/api";

const SCALES = {
  mood: ["very low", "low", "okay", "good", "great"],
  energy: ["drained", "low", "steady", "good", "full"],
  stress: ["calm", "a little", "some", "a lot", "overwhelmed"],
} as const;
type ScaleKey = keyof typeof SCALES;

const PRESET_TAGS = ["work", "exercise", "outdoors", "friends", "family", "screens late", "caffeine late", "alcohol", "unwell", "travel"];

function dayLabel(day: string, opts: Intl.DateTimeFormatOptions = { weekday: "short", day: "numeric", month: "short" }) {
  return new Date(day + "T00:00:00").toLocaleDateString(undefined, opts);
}

function lastNDays(today: string, n: number) {
  const out: string[] = [];
  const d = new Date(today + "T00:00:00");
  for (let i = n - 1; i >= 0; i--) {
    const x = new Date(d);
    x.setDate(d.getDate() - i);
    out.push(localDay(x));
  }
  return out;
}

function Scale({ k, value, onChange }: { k: ScaleKey; value: number | null; onChange: (v: number | null) => void }) {
  return (
    <div>
      <p className="text-[13px] text-muted capitalize">{k}</p>
      <div className="mt-1.5 flex flex-wrap gap-1.5" role="radiogroup" aria-label={k}>
        {SCALES[k].map((word, i) => {
          const v = i + 1;
          const active = value === v;
          return (
            <button
              key={word}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => onChange(active ? null : v)}
              className={`rounded-full border px-3 py-1 text-[12px] transition-colors ${
                active ? "border-foreground bg-foreground text-void" : "border-border-soft text-muted hover:text-foreground"
              }`}
            >
              {word}
            </button>
          );
        })}
      </div>
    </div>
  );
}

function CheckinForm({ day, existing, onSaved }: { day: string; existing: Checkin | undefined; onSaved: () => void }) {
  const [mood, setMood] = useState<number | null>(existing?.mood ?? null);
  const [energy, setEnergy] = useState<number | null>(existing?.energy ?? null);
  const [stress, setStress] = useState<number | null>(existing?.stress ?? null);
  const [sleep, setSleep] = useState(existing?.sleep_hours != null ? String(existing.sleep_hours) : "");
  const [tags, setTags] = useState<string[]>(existing?.tags ?? []);
  const [custom, setCustom] = useState("");
  const [note, setNote] = useState(existing?.note ?? "");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const toggleTag = (t: string) => setTags((prev) => (prev.includes(t) ? prev.filter((x) => x !== t) : [...prev, t]));
  const allTags = Array.from(new Set([...PRESET_TAGS, ...tags]));

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      await saveCheckin({
        day,
        mood,
        energy,
        stress,
        sleep_hours: sleep.trim() === "" ? null : Number(sleep),
        tags,
        note: note.trim() || null,
      });
      setMessage("Saved.");
      onSaved();
    } catch (err) {
      setMessage(humanize(err, "Couldn't save that."));
    } finally {
      setBusy(false);
    }
  }

  const today = day === localDay();
  return (
    <form onSubmit={save} className="space-y-5 rounded-2xl border border-border-soft bg-surface p-5">
      <p className="text-[15px] text-foreground">{today ? "How are you today?" : `How was ${dayLabel(day, { weekday: "long", day: "numeric", month: "long" })}?`}</p>
      <Scale k="mood" value={mood} onChange={setMood} />
      <Scale k="energy" value={energy} onChange={setEnergy} />
      <Scale k="stress" value={stress} onChange={setStress} />
      <div className="grid gap-5 sm:grid-cols-[160px_1fr]">
        <div>
          <label htmlFor="sleep" className="text-[13px] text-muted">
            Sleep last night
          </label>
          <div className="mt-1.5 flex items-center gap-2">
            <input
              id="sleep"
              type="number"
              inputMode="decimal"
              min={0}
              max={24}
              step={0.5}
              value={sleep}
              onChange={(e) => setSleep(e.target.value)}
              className="w-20 rounded-lg border border-border-soft bg-void px-3 py-1.5 text-[14px] text-foreground focus:outline-none focus:ring-1 focus:ring-foreground/30"
            />
            <span className="text-[13px] text-faint">hours</span>
          </div>
        </div>
        <div>
          <p className="text-[13px] text-muted">What was the day like?</p>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {allTags.map((t) => (
              <button
                key={t}
                type="button"
                aria-pressed={tags.includes(t)}
                onClick={() => toggleTag(t)}
                className={`rounded-full border px-2.5 py-0.5 text-[12px] transition-colors ${
                  tags.includes(t) ? "border-foreground bg-foreground text-void" : "border-border-soft text-muted hover:text-foreground"
                }`}
              >
                {t}
              </button>
            ))}
            <input
              value={custom}
              onChange={(e) => setCustom(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  const t = custom.trim().toLowerCase();
                  if (t && !tags.includes(t)) setTags([...tags, t]);
                  setCustom("");
                }
              }}
              placeholder="add your own"
              aria-label="Add a tag"
              maxLength={30}
              className="w-28 rounded-full border border-border-soft bg-void px-2.5 py-0.5 text-[12px] text-foreground placeholder:text-faint focus:outline-none"
            />
          </div>
        </div>
      </div>
      <div>
        <label htmlFor="note" className="text-[13px] text-muted">
          Anything else? <span className="text-faint">(optional)</span>
        </label>
        <textarea
          id="note"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          rows={2}
          maxLength={1000}
          className="mt-1.5 w-full resize-none rounded-xl border border-border-soft bg-void px-4 py-2.5 text-[14px] text-foreground focus:outline-none focus:ring-1 focus:ring-foreground/30"
        />
      </div>
      <div className="flex items-center gap-3">
        <button type="submit" disabled={busy} className="rounded-xl bg-foreground px-4 py-2.5 text-[13px] font-medium text-void disabled:opacity-40">
          {existing ? "Update check-in" : "Save check-in"}
        </button>
        {message && <p role="status" className="text-[13px] text-muted">{message}</p>}
      </div>
    </form>
  );
}

/** Thirty days of mood, one bar per day; a day without a check-in is an empty slot, not a zero. */
function MoodChart({ days, byDay }: { days: string[]; byDay: Map<string, Checkin> }) {
  const [active, setActive] = useState<number | null>(null);
  const H = 120;
  const hovered = active !== null ? byDay.get(days[active]) : undefined;

  return (
    <figure>
      <div className="relative flex" style={{ height: H }}>
        {/* y labels and recessive grid at 1, 3 and 5 */}
        <div className="relative w-16 shrink-0 font-mono text-[10px] text-faint" aria-hidden>
          {[5, 3, 1].map((v) => (
            <span key={v} className="absolute right-2 -translate-y-1/2" style={{ top: H - (v / 5) * H }}>
              {SCALES.mood[v - 1]}
            </span>
          ))}
        </div>
        <div className="relative flex-1">
          {[5, 3, 1].map((v) => (
            <div key={v} aria-hidden className="absolute inset-x-0 border-t border-border-soft" style={{ top: H - (v / 5) * H }} />
          ))}
          <div className="absolute inset-0 flex items-end gap-[2px]" onMouseLeave={() => setActive(null)}>
            {days.map((d, i) => {
              const c = byDay.get(d);
              const mood = c?.mood ?? null;
              return (
                <button
                  key={d}
                  type="button"
                  tabIndex={0}
                  onMouseEnter={() => setActive(i)}
                  onFocus={() => setActive(i)}
                  onBlur={() => setActive(null)}
                  aria-label={`${dayLabel(d)}: ${mood ? `mood ${SCALES.mood[mood - 1]}` : "no check-in"}`}
                  className="relative flex h-full flex-1 items-end focus-visible:outline-none"
                >
                  {mood ? (
                    <span
                      className={`block w-full rounded-t-[4px] ${active === i ? "bg-foreground" : "bg-muted"}`}
                      style={{ height: `${(mood / 5) * 100}%` }}
                    />
                  ) : (
                    <span className={`block h-px w-full ${active === i ? "bg-foreground" : "bg-border"}`} />
                  )}
                </button>
              );
            })}
          </div>
          {active !== null && (
            <div
              role="tooltip"
              className="pointer-events-none absolute -top-2 z-10 w-48 -translate-x-1/2 -translate-y-full rounded-lg border border-border bg-overlay px-3 py-2 text-[12px]"
              style={{ left: `${((active + 0.5) / days.length) * 100}%` }}
            >
              <p className="text-foreground">{dayLabel(days[active])}</p>
              {hovered ? (
                <p className="mt-0.5 text-muted">
                  {hovered.mood ? `mood ${SCALES.mood[hovered.mood - 1]}` : "no mood"}
                  {hovered.sleep_hours != null ? ` · ${hovered.sleep_hours}h sleep` : ""}
                  {hovered.tags.length ? ` · ${hovered.tags.join(", ")}` : ""}
                </p>
              ) : (
                <p className="mt-0.5 text-faint">No check-in</p>
              )}
            </div>
          )}
        </div>
      </div>
      <figcaption className="ml-16 mt-1.5 flex justify-between font-mono text-[10px] text-faint">
        <span>{dayLabel(days[0], { day: "numeric", month: "short" })}</span>
        <span>today</span>
      </figcaption>
    </figure>
  );
}

function WeekTile({ label, now, before, unit = "" }: { label: string; now: number | null; before: number | null; unit?: string }) {
  const diff = now != null && before != null ? Math.round((now - before) * 10) / 10 : null;
  return (
    <div className="rounded-xl border border-border-soft px-4 py-3">
      <p className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint">{label}</p>
      <p className="mt-1 text-[20px] text-foreground">{now != null ? `${now}${unit}` : "–"}</p>
      <p className="font-mono text-[11px] text-faint">
        {diff == null ? "no week before" : diff === 0 ? "same as last week" : `${diff > 0 ? "+" : ""}${diff}${unit} vs last week`}
      </p>
    </div>
  );
}

export default function WellbeingPage() {
  const [data, setData] = useState<WellbeingOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editDay, setEditDay] = useState(localDay());
  const [inReflection, setInReflection] = useState(true);

  function load() {
    getWellbeing(30)
      .then((d) => {
        setData(d);
        setInReflection(d.in_reflection);
      })
      .catch(() => setError("Couldn't load your check-ins."));
  }

  useEffect(() => {
    load();
  }, []);

  const byDay = useMemo(() => new Map((data?.checkins ?? []).map((c) => [c.day, c])), [data]);
  const days = useMemo(() => (data ? lastNDays(data.today, 30) : []), [data]);

  async function remove(day: string) {
    const ok = await confirmAction({
      title: `Delete the check-in for ${dayLabel(day)}?`,
      confirmLabel: "Delete",
      danger: true,
    });
    if (!ok) return;
    try {
      await deleteCheckin(day);
      load();
    } catch (e) {
      toastError(e, "Couldn't delete that check-in. Try again.");
    }
  }

  async function toggleReflection() {
    const next = !inReflection;
    setInReflection(next);
    try {
      await savePrivacySettings({ wellbeing_in_reflection: next });
    } catch {
      setInReflection(!next);
    }
  }

  const ins = data?.insights;
  const week: WeekSummary | undefined = ins?.this_week;

  return (
    <AppPage eyebrow="Wellbeing" title="How you've been" width="max-w-5xl">
      <p className="max-w-2xl text-[14px] text-muted">
        A ten-second check-in a day. After a few weeks, Ember can show you patterns you&apos;d miss from inside, like
        short nights before hard days. It notices; it doesn&apos;t diagnose.
      </p>

      {error && <p className="mt-6 text-[14px] text-muted">{error}</p>}

      {ins?.support && (
        <div role="note" className="mt-6 rounded-2xl border border-border bg-surface px-5 py-4">
          <p className="flex items-center gap-2 text-[15px] text-foreground">
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" aria-hidden />
            Your last {ins.low_run} check-ins were low.
          </p>
          <p className="mt-1 max-w-2xl text-[14px] text-muted">
            If things feel heavy, talking to someone you trust, or to a doctor or counsellor, can help. If you are in danger,
            contact your local emergency number now.
          </p>
        </div>
      )}

      {data && (
        <div className="mt-6 grid items-start gap-5 lg:grid-cols-[1fr_340px]">
          <div className="space-y-5">
            <CheckinForm key={editDay} day={editDay} existing={byDay.get(editDay)} onSaved={load} />
            {editDay !== localDay() && (
              <button type="button" onClick={() => setEditDay(localDay())} className="font-mono text-[11px] text-faint underline-offset-4 hover:text-foreground hover:underline">
                back to today
              </button>
            )}

            <section className="rounded-2xl border border-border-soft bg-surface p-5">
              <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">Mood, last 30 days</h2>
              <div className="mt-6">
                <MoodChart days={days} byDay={byDay} />
              </div>
            </section>

            <section className="rounded-2xl border border-border-soft bg-surface p-5">
              <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">Every check-in</h2>
              {data.checkins.length === 0 ? (
                <p className="mt-3 text-[14px] text-muted">None yet.</p>
              ) : (
                <div className="mt-3 overflow-x-auto">
                  <table className="w-full text-left text-[13px]">
                    <thead className="font-mono text-[10px] uppercase tracking-[0.15em] text-faint">
                      <tr>
                        <th className="py-2 pr-3 font-normal">Day</th>
                        <th className="py-2 pr-3 font-normal">Mood</th>
                        <th className="py-2 pr-3 font-normal">Energy</th>
                        <th className="py-2 pr-3 font-normal">Stress</th>
                        <th className="py-2 pr-3 font-normal">Sleep</th>
                        <th className="py-2 pr-3 font-normal">Tags</th>
                        <th className="py-2 font-normal">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border-soft">
                      {[...data.checkins].reverse().map((c) => (
                        <tr key={c.day} className="text-muted">
                          <td className="py-2 pr-3 text-foreground">{dayLabel(c.day)}</td>
                          <td className="py-2 pr-3">{c.mood ? SCALES.mood[c.mood - 1] : "–"}</td>
                          <td className="py-2 pr-3">{c.energy ? SCALES.energy[c.energy - 1] : "–"}</td>
                          <td className="py-2 pr-3">{c.stress ? SCALES.stress[c.stress - 1] : "–"}</td>
                          <td className="py-2 pr-3">{c.sleep_hours != null ? `${c.sleep_hours}h` : "–"}</td>
                          <td className="py-2 pr-3">{c.tags.join(", ") || "–"}</td>
                          <td className="whitespace-nowrap py-2 text-right">
                            <button type="button" onClick={() => setEditDay(c.day)} className="font-mono text-[10px] uppercase tracking-widest text-faint hover:text-foreground">
                              edit
                            </button>
                            <button type="button" onClick={() => remove(c.day)} className="ml-3 font-mono text-[10px] uppercase tracking-widest text-faint hover:text-foreground">
                              delete
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>

          <div className="space-y-5">
            <section className="rounded-2xl border border-border-soft bg-surface p-5">
              <div className="flex items-baseline justify-between">
                <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">This week</h2>
                <p className="font-mono text-[11px] text-muted">
                  {ins!.streak > 0 ? `${ins!.streak}-day streak` : "no streak yet"}
                </p>
              </div>
              <div className="mt-3 grid grid-cols-2 gap-2">
                <WeekTile label="Mood" now={week!.mood} before={ins!.last_week.mood} />
                <WeekTile label="Energy" now={week!.energy} before={ins!.last_week.energy} />
                <WeekTile label="Stress" now={week!.stress} before={ins!.last_week.stress} />
                <WeekTile label="Sleep" now={week!.sleep_hours} before={ins!.last_week.sleep_hours} unit="h" />
              </div>
              <p className="mt-2 font-mono text-[10px] text-faint">mood, energy and stress out of 5 · {week!.days} of 7 days</p>
            </section>

            <section className="rounded-2xl border border-border-soft bg-surface p-5">
              <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">Patterns</h2>
              {ins!.notes.length === 0 ? (
                <p className="mt-3 text-[14px] text-muted">
                  Nothing clear yet. Patterns show up after a couple of weeks, and only with enough days on both sides.
                </p>
              ) : (
                <ul className="mt-3 space-y-2.5">
                  {ins!.notes.map((n) => (
                    <li key={n.text} className="text-[14px] leading-relaxed text-foreground">
                      {n.text}
                    </li>
                  ))}
                </ul>
              )}
              <p className="mt-3 text-[12px] text-faint">These go together; that doesn&apos;t mean one causes the other.</p>
            </section>

            <section className="rounded-2xl border border-border-soft bg-surface p-5">
              <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">Privacy</h2>
              <p className="mt-2 text-[14px] text-muted">Check-ins never go into your chats.</p>
              <label className="mt-3 flex items-start gap-2 text-[14px] text-foreground">
                <input type="checkbox" checked={inReflection} onChange={toggleReflection} className="mt-1 accent-[var(--color-foreground)]" />
                Include a summary of them in my weekly reflection
              </label>
            </section>
          </div>
        </div>
      )}
    </AppPage>
  );
}
