"use client";

/**
 * The weekly review: close out a week and point the next one. What happened
 * (counted, not summarized), how last week's priorities went, what's still
 * open and needs a decision, the user's own notes, and up to three priorities
 * for next week, which can become commitments. Finishing counts toward a
 * streak. /review?week=YYYY-MM-DD opens another week.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { AppPage } from "@/components/app-page";
import { CommitmentRow } from "@/components/commitment-row";
import {
  getWeeklyReview,
  saveWeeklyReview,
  writeWeekReflection,
  type OpenLoop,
  type ReviewIntention,
  type ReviewWellbeing,
  type WeeklyReviewOverview,
} from "@/lib/api";
import { notifyLoopsChanged } from "@/lib/commitments";
import { humanize } from "@/lib/errors";

type Draft = { text: string; commit: boolean };
const EMPTY_DRAFTS: Draft[] = [
  { text: "", commit: true },
  { text: "", commit: true },
  { text: "", commit: true },
];

const field =
  "w-full rounded-xl border border-border-soft bg-void px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30";
const smallAction =
  "font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground disabled:opacity-40";

function Card({ title, action, children }: { title: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-2xl border border-border-soft bg-surface p-5">
      <div className="flex items-center justify-between gap-3">
        <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">{title}</h2>
        {action}
      </div>
      <div className="mt-3">{children}</div>
    </section>
  );
}

function Stat({ n, label }: { n: number | string; label: string }) {
  return (
    <div className="rounded-xl border border-border-soft bg-void px-4 py-3">
      <p className="font-display text-2xl font-semibold tabular-nums text-foreground">{n}</p>
      <p className="mt-0.5 text-[12px] text-muted">{label}</p>
    </div>
  );
}

function feeling(now: ReviewWellbeing, before: ReviewWellbeing): string | null {
  if (!now.checkins) return null;
  const parts: string[] = [];
  const add = (label: string, a: number | null, b: number | null, unit = "/5") => {
    if (a === null) return;
    parts.push(`${label} ${a}${unit}${b !== null ? ` (week before ${b})` : ""}`);
  };
  add("mood", now.mood, before.mood);
  add("energy", now.energy, before.energy);
  add("stress", now.stress, before.stress);
  add("sleep", now.sleep_hours, before.sleep_hours, "h");
  return `${now.checkins} ${now.checkins === 1 ? "check-in" : "check-ins"}${parts.length ? ": " + parts.join(", ") : ""}.`;
}

function intentionState(i: ReviewIntention): string {
  if (!i.commit || !i.status) return "not a commitment";
  if (i.status === "done") return "done";
  if (i.status === "dropped") return "dropped";
  return i.loop?.overdue ? "still open, overdue" : "still open";
}

function weekFromUrl(): string | undefined {
  const w = new URLSearchParams(window.location.search).get("week");
  return w && /^\d{4}-\d{2}-\d{2}$/.test(w) ? w : undefined;
}

export default function WeeklyReviewPage() {
  const [data, setData] = useState<WeeklyReviewOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [wentWell, setWentWell] = useState("");
  const [toChange, setToChange] = useState("");
  const [drafts, setDrafts] = useState<Draft[]>(EMPTY_DRAFTS);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [writing, setWriting] = useState(false);
  const [reflectionNote, setReflectionNote] = useState<string | null>(null);
  const [clear, setClear] = useState<OpenLoop[]>([]);
  const saved = useRef({ wentWell: "", toChange: "", drafts: JSON.stringify(EMPTY_DRAFTS) });

  const apply = useCallback((o: WeeklyReviewOverview) => {
    setData(o);
    setClear(o.to_clear);
    const r = o.review;
    const ww = r?.went_well ?? "";
    const tc = r?.to_change ?? "";
    const ds = EMPTY_DRAFTS.map((d, i) => {
      const it = r?.intentions[i];
      return it ? { text: it.text, commit: it.commit } : d;
    });
    setWentWell(ww);
    setToChange(tc);
    setDrafts(ds);
    saved.current = { wentWell: ww, toChange: tc, drafts: JSON.stringify(ds) };
  }, []);

  const load = useCallback(
    (week?: string) => {
      setError(null);
      getWeeklyReview(week)
        .then(apply)
        .catch(() => setError("Couldn't load the review. Try again in a moment."));
    },
    [apply],
  );

  useEffect(() => {
    Promise.resolve().then(() => load(weekFromUrl()));
  }, [load]);

  function goTo(week: string) {
    const url = new URL(window.location.href);
    url.searchParams.set("week", week);
    window.history.replaceState(null, "", url.toString());
    setData(null);
    load(week);
  }

  async function save(extra: { complete?: boolean } = {}, force = false) {
    if (!data) return;
    const changed =
      wentWell !== saved.current.wentWell ||
      toChange !== saved.current.toChange ||
      JSON.stringify(drafts) !== saved.current.drafts;
    if (!changed && !force && extra.complete === undefined) return;
    setSaving(true);
    setSaveError(null);
    const sent = { wentWell, toChange, drafts: JSON.stringify(drafts) };
    try {
      const o = await saveWeeklyReview({
        week: data.week.start,
        went_well: wentWell,
        to_change: toChange,
        intentions: drafts.filter((d) => d.text.trim()).map((d) => ({ text: d.text.trim(), commit: d.commit })),
        ...extra,
      });
      // Keep the form as it is: the user may have typed or clicked while
      // this was saving, and the server's copy would undo that.
      saved.current = sent;
      setData(o);
      setClear(o.to_clear);
      notifyLoopsChanged();
    } catch (e) {
      setSaveError(humanize(e, "Couldn't save. Try again."));
    } finally {
      setSaving(false);
    }
  }

  async function writeReflection() {
    if (!data) return;
    setWriting(true);
    setReflectionNote(null);
    try {
      const o = await writeWeekReflection(data.week.start);
      setData((d) => (d ? { ...d, reflection: o.reflection } : o));
      if (!o.reflection_written) setReflectionNote("There wasn't enough from this week to reflect on yet.");
    } catch {
      setReflectionNote("Couldn't write it just now. Try again later.");
    } finally {
      setWriting(false);
    }
  }

  const done = Boolean(data?.review?.completed_at);
  const s = data?.stats;

  return (
    <AppPage
      eyebrow="Weekly review"
      title={data ? (data.week.is_current ? "This week" : data.week.label) : "Weekly review"}
      actions={
        data && (
          <div className="flex items-center gap-3">
            <button type="button" onClick={() => goTo(data.week.previous)} className={smallAction}>
              previous week
            </button>
            {data.week.next && (
              <button type="button" onClick={() => goTo(data.week.next!)} className={smallAction}>
                next week
              </button>
            )}
          </div>
        )
      }
    >
      {error && <p className="text-[14px] text-muted">{error}</p>}
      {!data && !error && <p className="text-[14px] text-faint">Loading…</p>}

      {data && s && (
        <div className="space-y-4">
          <p className="text-[14px] text-muted">
            {data.week.label}
            {data.streak > 0 && (
              <span className="text-faint">
                {" "}
                · {data.streak} {data.streak === 1 ? "week" : "weeks"} reviewed in a row
              </span>
            )}
            {done && data.review?.completed_at && (
              <span className="text-faint">
                {" "}
                · reviewed{" "}
                {new Date(data.review.completed_at).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}
              </span>
            )}
          </p>

          <Card title="The week">
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Stat n={s.commitments.done} label="commitments done" />
              <Stat n={s.commitments.added} label="new commitments" />
              <Stat n={s.decisions.made} label={s.decisions.made === 1 ? "decision made" : "decisions made"} />
              <Stat n={s.memories} label={s.memories === 1 ? "new memory" : "new memories"} />
            </div>
            <div className="mt-4 space-y-1.5 text-[13px] text-muted">
              {s.commitments.done_items.length > 0 && (
                <p>
                  <span className="text-foreground">Done:</span> {s.commitments.done_items.join("; ")}
                  {s.commitments.done > s.commitments.done_items.length &&
                    `; and ${s.commitments.done - s.commitments.done_items.length} more`}
                </p>
              )}
              {s.commitments.dropped > 0 && <p>Let go of {s.commitments.dropped}.</p>}
              {s.decisions.looked_back > 0 && (
                <p>
                  Looked back on {s.decisions.looked_back} {s.decisions.looked_back === 1 ? "decision" : "decisions"}.
                </p>
              )}
              <p>
                {s.chats.messages
                  ? `${s.chats.messages} ${s.chats.messages === 1 ? "message" : "messages"} across ${s.chats.conversations} ${
                      s.chats.conversations === 1 ? "chat" : "chats"
                    }.`
                  : "No chats this week."}
              </p>
              {feeling(s.wellbeing, s.wellbeing_before) && <p>{feeling(s.wellbeing, s.wellbeing_before)}</p>}
            </div>
          </Card>

          {data.last_week_intentions.length > 0 && (
            <Card title="Last week's priorities">
              <ul className="space-y-2">
                {data.last_week_intentions.map((i) => (
                  <li key={i.text} className="flex items-baseline justify-between gap-4">
                    <span className={`text-[14px] ${i.status === "done" ? "text-muted line-through" : "text-foreground"}`}>
                      {i.text}
                    </span>
                    <span className="shrink-0 font-mono text-[11px] text-faint">{intentionState(i)}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card
            title="Reflection"
            action={
              data.week.is_current && (
                <button type="button" onClick={writeReflection} disabled={writing} className={smallAction}>
                  {writing ? "writing…" : data.reflection ? "write again" : "write one"}
                </button>
              )
            }
          >
            {data.reflection ? (
              <p className="text-[14px] leading-relaxed text-foreground">{data.reflection.summary}</p>
            ) : (
              <p className="text-[14px] text-muted">
                {writing
                  ? "Reading the week. This can take a minute."
                  : data.week.is_current
                    ? "No reflection for this week yet. Ember can write one from what you said and did."
                    : "No reflection was written for this week."}
              </p>
            )}
            {reflectionNote && <p className="mt-2 text-[13px] text-muted">{reflectionNote}</p>}
          </Card>

          {(clear.length > 0 || data.decisions_due.length > 0) && (
            <Card title="Clear the decks">
              {clear.length > 0 && (
                <>
                  <p className="mb-3 text-[13px] text-muted">
                    Overdue or without a date. Finish, move, or let go of each, so what&apos;s left is real.
                  </p>
                  <ul className="space-y-2">
                    {clear.map((l) => (
                      <CommitmentRow
                        key={l.id}
                        loop={l}
                        onUpdated={(u) => setClear((prev) => prev.map((x) => (x.id === u.id ? u : x)))}
                        onRemoved={(id) => setClear((prev) => prev.filter((x) => x.id !== id))}
                      />
                    ))}
                  </ul>
                </>
              )}
              {data.decisions_due.length > 0 && (
                <div className={clear.length ? "mt-5" : ""}>
                  <p className="mb-2 text-[13px] text-muted">Decisions due for a look back:</p>
                  <ul className="space-y-1">
                    {data.decisions_due.map((d) => (
                      <li key={d.id}>
                        <Link href="/decisions" className="text-[14px] text-foreground underline-offset-4 hover:underline">
                          {d.title}
                        </Link>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </Card>
          )}

          {data.coming_up.length > 0 && (
            <Card title={data.week.is_current ? "Next week on your calendar" : "The week after, on your calendar"}>
              <ul className="space-y-1.5">
                {data.coming_up.map((e) => (
                  <li key={e.id} className="flex gap-4 text-[14px]">
                    <span className="w-28 shrink-0 font-mono text-[12px] text-faint">
                      {new Date(`${e.day}T00:00:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric" })}
                      {" "}
                      {e.all_day ? "" : e.time}
                    </span>
                    <span className="text-foreground">{e.title}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card title="Your notes">
            <div className="space-y-4">
              <label className="block">
                <span className="text-[13px] text-muted">What went well?</span>
                <textarea
                  value={wentWell}
                  onChange={(e) => setWentWell(e.target.value)}
                  onBlur={() => save()}
                  rows={3}
                  maxLength={4000}
                  className={`${field} mt-1.5 resize-y`}
                />
              </label>
              <label className="block">
                <span className="text-[13px] text-muted">What would you do differently?</span>
                <textarea
                  value={toChange}
                  onChange={(e) => setToChange(e.target.value)}
                  onBlur={() => save()}
                  rows={3}
                  maxLength={4000}
                  className={`${field} mt-1.5 resize-y`}
                />
              </label>
              <p className="text-[12px] text-faint">Only you see these. Ember doesn&apos;t learn from them.</p>
            </div>
          </Card>

          <Card title={data.week.is_current ? "Next week" : "The week after"}>
            <p className="mb-3 text-[13px] text-muted">
              Up to three things that matter most. Ember keeps them in mind in your chats, and ticked ones become
              commitments, due at the end of that week, when you finish the review.
            </p>
            <div className="space-y-2">
              {drafts.map((d, i) => (
                <div key={i} className="flex flex-col gap-2 sm:flex-row sm:items-center">
                  <input
                    value={d.text}
                    onChange={(e) => setDrafts((prev) => prev.map((x, j) => (j === i ? { ...x, text: e.target.value } : x)))}
                    onBlur={() => save()}
                    maxLength={200}
                    placeholder={["The one thing that would make the week", "Something else that matters", "And one more, if there is"][i]}
                    aria-label={`Priority ${i + 1}`}
                    className={field}
                  />
                  <label className="flex shrink-0 items-center gap-2 text-[12px] text-muted">
                    <input
                      type="checkbox"
                      checked={d.commit}
                      onChange={(e) => setDrafts((prev) => prev.map((x, j) => (j === i ? { ...x, commit: e.target.checked } : x)))}
                      className="accent-foreground"
                    />
                    add to commitments
                  </label>
                </div>
              ))}
            </div>
            {data.review?.intentions.some((i) => i.loop_id) && (
              <p className="mt-3 text-[12px] text-faint">
                Added to commitments.{" "}
                <Link href="/commitments" className="underline-offset-4 hover:text-foreground hover:underline">
                  see them
                </Link>
              </p>
            )}
          </Card>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
            <p className="text-[13px] text-muted">
              {saveError ?? (saving ? "Saving…" : done ? "This week is reviewed. Changes save as you go." : "Changes save as you go.")}
            </p>
            {done ? (
              <button type="button" onClick={() => save({ complete: false })} disabled={saving} className={smallAction}>
                mark not done
              </button>
            ) : (
              <button
                type="button"
                onClick={() => save({ complete: true }, true)}
                disabled={saving}
                className="rounded-xl bg-foreground px-5 py-2.5 text-[14px] font-medium text-void transition-opacity hover:opacity-90 disabled:opacity-50"
              >
                Finish review
              </button>
            )}
          </div>

          {data.history.length > 0 && (
            <Card title="Past reviews">
              <ul className="space-y-1.5">
                {data.history.map((h) => (
                  <li key={h.week_start} className="flex items-baseline justify-between gap-4">
                    <button
                      type="button"
                      onClick={() => goTo(h.week_start)}
                      className={`text-left text-[14px] underline-offset-4 hover:underline ${
                        h.week_start === data.week.start ? "text-foreground" : "text-muted"
                      }`}
                    >
                      {h.label}
                    </button>
                    <span className="font-mono text-[11px] text-faint">{h.completed ? "reviewed" : "started"}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </div>
      )}
    </AppPage>
  );
}
