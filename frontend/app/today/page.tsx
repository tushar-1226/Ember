"use client";

/**
 * The daily brief: one page with today's share of everything Ember tracks, so
 * the user doesn't have to visit six screens to learn that nothing needs them.
 * The data comes from one /brief call; the resurfaced memory, which needs a
 * model, loads on its own in its card.
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import { AppPage } from "@/components/app-page";
import { CommitmentRow } from "@/components/commitment-row";
import { MeetingBriefPanel } from "@/components/meeting-brief";
import { ResurfacingCard } from "@/components/resurfacing-card";
import {
  getAgenda,
  getBrief,
  getOnboarding,
  type Agenda,
  type BriefFact,
  type DailyBrief,
  type OnboardingStatus,
} from "@/lib/api";
import { daysFromToday, dueLabel } from "@/lib/commitments";
import { humanize } from "@/lib/errors";

function greeting(d: Date) {
  const h = d.getHours();
  if (h >= 5 && h < 12) return "Good morning";
  if (h >= 12 && h < 17) return "Good afternoon";
  if (h >= 17 && h < 22) return "Good evening";
  return "Still up";
}

function endsLabel(f: BriefFact, now: Date) {
  const end = new Date(f.ends_at);
  const days = daysFromToday(end, now);
  const when =
    days <= 0 ? "today" : days === 1 ? "tomorrow" : end.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short" });
  return f.stated ? `ends ${when}` : `probably over by ${when}`;
}

function relative(ts: string | null, now: Date) {
  if (!ts) return "";
  const mins = Math.round((now.getTime() - new Date(ts).getTime()) / 60_000);
  if (mins < 60) return `${Math.max(1, mins)} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours} h ago`;
  return new Date(ts).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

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

// Ways in for someone just starting, each a chat with the first words filled in.
const STARTERS = [
  { title: "Tell Ember about a plan", body: "Plans with a date become commitments that show up here when they're due.", ask: "This week I want to " },
  { title: "Mention someone you work with", body: "People you talk about get a page of their own in People.", ask: "I've been working with " },
  { title: "Think through a decision", body: "Write it down now and look back on how it turned out.", href: "/decisions" },
];
const STARTERS_DISMISSED_KEY = "ember:starters-dismissed";

const linkAction = "font-mono text-[11px] text-faint underline-offset-4 hover:text-foreground hover:underline";

export default function TodayPage() {
  const router = useRouter();
  const { data: session } = useSession();
  const [brief, setBrief] = useState<DailyBrief | null>(null);
  const [loadedAt, setLoadedAt] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ask, setAsk] = useState("");
  const [onboarding, setOnboarding] = useState<OnboardingStatus | null>(null);
  const [startersDismissed, setStartersDismissed] = useState(true);
  const [agenda, setAgenda] = useState<Agenda | null>(null);
  const [openBrief, setOpenBrief] = useState<string | null>(null);

  useEffect(() => {
    getAgenda(1)
      .then(setAgenda)
      .catch(() => setAgenda(null));
    // A brief or after-meeting notification links here with ?brief=<key>.
    const key = new URLSearchParams(window.location.search).get("brief");
    // Read after mount: the server render has no URL to read it from.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (key) setOpenBrief(key);
  }, []);

  function toggleBrief(key: string) {
    setOpenBrief((cur) => (cur === key ? null : key));
  }

  const load = useCallback(() => {
    getBrief()
      .then((b) => {
        setBrief(b);
        setLoadedAt(new Date());
        setError(null);
      })
      .catch((e) => setError(humanize(e, "Couldn't put today's brief together. Try again in a moment.")));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // A new account goes through the welcome steps first.
  useEffect(() => {
    getOnboarding()
      .then((s) => {
        if (!s.done) {
          router.replace("/welcome");
          return;
        }
        setOnboarding(s);
        setStartersDismissed(localStorage.getItem(STARTERS_DISMISSED_KEY) === "1");
      })
      .catch(() => {
        /* Today works without it */
      });
  }, [router]);

  function dismissStarters() {
    localStorage.setItem(STARTERS_DISMISSED_KEY, "1");
    setStartersDismissed(true);
  }

  const name = onboarding?.display_name || session?.user?.name?.split(" ")[0];
  const now = loadedAt ?? new Date(0);
  const title = loadedAt ? `${greeting(now)}${name ? `, ${name}` : ""}` : "Today";
  const eyebrow = loadedAt
    ? now.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })
    : "Today";

  const c = brief?.commitments;
  const due = c ? [...c.overdue, ...c.today] : [];

  const summary: string[] = [];
  if (c) {
    if (c.overdue.length) summary.push(`${c.overdue.length} overdue`);
    if (c.today.length) summary.push(`${c.today.length} due today`);
    if (c.this_week.length) summary.push(`${c.this_week.length} more this week`);
  }
  if (brief?.ending_soon.length) summary.push(`${brief.ending_soon.length} ending soon`);
  if (brief?.decisions_due.length) summary.push(brief.decisions_due.length === 1 ? "a decision to look back on" : `${brief.decisions_due.length} decisions to look back on`);
  if (brief?.birthdays.length) summary.push(brief.birthdays.length === 1 ? "a birthday this week" : `${brief.birthdays.length} birthdays this week`);
  if (brief && (brief.review.pending_changes || brief.review.fading)) summary.push("a few memories to review");

  return (
    <AppPage eyebrow={eyebrow} title={title} width="max-w-5xl">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          const q = ask.trim();
          router.push(q ? `/reflect?new=1&ask=${encodeURIComponent(q)}` : "/reflect?new=1");
        }}
        className="flex gap-2"
      >
        <input
          value={ask}
          onChange={(e) => setAsk(e.target.value)}
          placeholder="What's on your mind?"
          aria-label="Start a chat"
          className="w-full rounded-xl border border-border-soft bg-surface px-4 py-3 text-[15px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30"
        />
        <button type="submit" className="shrink-0 rounded-xl bg-foreground px-5 py-3 text-[13px] font-medium text-void">
          Chat
        </button>
      </form>

      {error && <p className="mt-8 text-[14px] text-muted">{error}</p>}
      {!brief && !error && (
        <div className="mt-8 grid gap-4 lg:grid-cols-[1fr_380px]" aria-busy="true" aria-label="Loading the brief">
          <div className="h-64 rounded-2xl border border-border-soft bg-surface" />
          <div className="h-64 rounded-2xl border border-border-soft bg-surface" />
        </div>
      )}

      {brief && c && (
        <>
          <p className="mt-6 text-[14px] text-muted">
            {summary.length ? summary.join(" · ") : "Nothing needs you today."}
            {c.closed_this_week > 0 && ` You closed ${c.closed_this_week} ${c.closed_this_week === 1 ? "thing" : "things"} this week.`}
          </p>

          {onboarding && onboarding.facts < 5 && !startersDismissed && (
            <section className="mt-6 rounded-2xl border border-border-soft bg-surface p-5" aria-label="Getting started">
              <div className="flex items-center justify-between gap-3">
                <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">Getting started</h2>
                <button type="button" onClick={dismissStarters} className={linkAction}>
                  hide
                </button>
              </div>
              <p className="mt-2 text-[14px] text-muted">
                Ember gets more useful the more it knows. A few ways to begin:
              </p>
              <div className="mt-4 grid gap-3 sm:grid-cols-3">
                {STARTERS.map((st) => (
                  <Link
                    key={st.title}
                    href={st.href ?? `/reflect?new=1&ask=${encodeURIComponent(st.ask ?? "")}`}
                    className="rounded-xl border border-border-soft p-4 transition-colors hover:border-foreground/40"
                  >
                    <p className="text-[14px] font-medium text-foreground">{st.title}</p>
                    <p className="mt-1 text-[13px] leading-relaxed text-muted">{st.body}</p>
                  </Link>
                ))}
              </div>
            </section>
          )}

          {/* Opened from a notification for a meeting that isn't on today's list. */}
          {openBrief && !agenda?.events.some((e) => e.key === openBrief) && (
            <div className="mt-6">
              <MeetingBriefPanel briefKey={openBrief} onClose={() => setOpenBrief(null)} />
            </div>
          )}

          <div className="mt-6 grid items-start gap-4 lg:grid-cols-[1fr_380px]">
            <div className="space-y-4">
              {agenda && agenda.feeds > 0 && (
                <Card title="Schedule" action={<Link href="/settings#calendar" className={linkAction}>calendars</Link>}>
                  {agenda.events.length === 0 ? (
                    <p className="text-[14px] text-muted">Nothing on your calendar today.</p>
                  ) : (
                    <ul className="space-y-2">
                      {agenda.events.map((e) => {
                        const past = !e.all_day && new Date(e.end_local).getTime() < now.getTime() - 60_000 && agenda.timezone === Intl.DateTimeFormat().resolvedOptions().timeZone;
                        const canBrief = !e.all_day && !!e.key;
                        return (
                          <li key={e.id}>
                            <div className="flex gap-4">
                              <span className={`w-14 shrink-0 font-mono text-[12px] tabular-nums ${past ? "text-faint" : "text-muted"}`}>
                                {e.all_day ? "all day" : e.time}
                              </span>
                              <span className="min-w-0 flex-1">
                                <span className={`block text-[14px] ${past ? "text-muted" : "text-foreground"}`}>{e.title}</span>
                                {(e.location || e.attendees?.length > 0) && (
                                  <span className="block truncate text-[12px] text-faint">
                                    {[e.attendees?.length ? `with ${e.attendees.slice(0, 3).join(", ")}${e.attendees.length > 3 ? ` +${e.attendees.length - 3}` : ""}` : null, e.location]
                                      .filter(Boolean)
                                      .join(" · ")}
                                  </span>
                                )}
                              </span>
                              {canBrief && (
                                <button
                                  type="button"
                                  onClick={() => toggleBrief(e.key as string)}
                                  aria-expanded={openBrief === e.key}
                                  className={linkAction}
                                >
                                  {openBrief === e.key ? "hide" : past ? "note" : "brief"}
                                </button>
                              )}
                            </div>
                            {canBrief && openBrief === e.key && (
                              <div className="mt-3">
                                <MeetingBriefPanel briefKey={e.key as string} onClose={() => setOpenBrief(null)} />
                              </div>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </Card>
              )}
              <Card title="Due" action={<Link href="/commitments" className={linkAction}>all commitments</Link>}>
                {due.length === 0 ? (
                  <p className="text-[14px] text-muted">Nothing due today.</p>
                ) : (
                  <ul className="space-y-2">
                    {due.map((l) => (
                      <CommitmentRow key={l.id} loop={l} onUpdated={load} onRemoved={load} showSource={false} />
                    ))}
                  </ul>
                )}
                {c.this_week.length > 0 && (
                  <div className="mt-4 border-t border-border-soft pt-3">
                    <p className="font-mono text-[11px] text-faint">Coming up</p>
                    <ul className="mt-2 space-y-1.5">
                      {c.this_week.map((l) => (
                        <li key={l.id} className="flex items-baseline justify-between gap-3 text-[14px]">
                          <span className="min-w-0 truncate text-foreground">{l.description}</span>
                          <span className="shrink-0 font-mono text-[11px] text-faint">{dueLabel(l, now)}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {c.undated_count > 0 && (
                  <p className="mt-3 font-mono text-[11px] text-faint">
                    {c.undated_count} open without a date ·{" "}
                    <Link href="/commitments" className="underline-offset-4 hover:text-foreground hover:underline">
                      give them one
                    </Link>
                  </p>
                )}
              </Card>

              {brief.decisions_due.length > 0 && (
                <Card title="Time to look back" action={<Link href="/decisions" className={linkAction}>journal</Link>}>
                  <ul className="space-y-2">
                    {brief.decisions_due.map((d) => (
                      <li key={d.id} className="flex items-baseline justify-between gap-3 text-[14px]">
                        <Link href="/decisions" className="min-w-0 text-foreground hover:underline">
                          {d.title}
                        </Link>
                        <span className="shrink-0 font-mono text-[11px] text-faint">decided {d.created_at ? new Date(d.created_at).toLocaleDateString(undefined, { day: "numeric", month: "short" }) : ""}</span>
                      </li>
                    ))}
                  </ul>
                  <p className="mt-3 text-[12px] text-faint">You wrote down what you expected. See how it turned out.</p>
                </Card>
              )}

              {(brief.ending_soon.length > 0 || brief.ended_recently.length > 0) && (
                <Card title="Ending soon">
                  <ul className="space-y-2">
                    {brief.ending_soon.map((f) => (
                      <li key={f.id} className="flex items-baseline justify-between gap-3 text-[14px]">
                        <span className="min-w-0 text-foreground">{f.fact}</span>
                        <span className="shrink-0 font-mono text-[11px] text-muted">{endsLabel(f, now)}</span>
                      </li>
                    ))}
                    {brief.ended_recently.map((f) => (
                      <li key={f.id} className="flex items-baseline justify-between gap-3 text-[14px]">
                        <span className="min-w-0 text-muted">{f.fact}</span>
                        <span className="shrink-0 font-mono text-[11px] text-faint">just ended</span>
                      </li>
                    ))}
                  </ul>
                  <p className="mt-3 text-[12px] text-faint">
                    Ember stops leaning on these once they&apos;re over, so old plans don&apos;t creep into answers.
                  </p>
                </Card>
              )}

              {brief.feed.length > 0 && (
                <Card title="From your integrations" action={<Link href="/flower/dashboard" className={linkAction}>open</Link>}>
                  <ul className="space-y-2">
                    {brief.feed.map((e) => (
                      <li key={e.id} className="text-[14px]">
                        <span className="text-foreground">{e.summary}</span>
                        <span className="ml-2 font-mono text-[11px] text-faint">
                          {e.provider} · {relative(e.timestamp, now)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </Card>
              )}
            </div>

            <div className="space-y-4">
              <ResurfacingCard />

              {!brief.wellbeing.checked_in_today && (
                <Card title="Check in">
                  <p className="text-[14px] text-muted">
                    How are you today? Ten seconds.
                    {brief.wellbeing.streak > 0 && ` Your streak is ${brief.wellbeing.streak} ${brief.wellbeing.streak === 1 ? "day" : "days"}.`}
                  </p>
                  <Link href="/wellbeing" className="mt-3 inline-block rounded-full bg-foreground px-3.5 py-1.5 text-[12px] font-medium text-void">
                    Check in
                  </Link>
                </Card>
              )}

              {brief.birthdays.length > 0 && (
                <Card title="Birthdays this week">
                  <ul className="space-y-2">
                    {brief.birthdays.map((b) => (
                      <li key={b.key} className="flex items-baseline justify-between gap-3 text-[14px]">
                        <Link href={`/people/${encodeURIComponent(b.key)}`} className="text-foreground hover:underline">
                          {b.name}
                        </Link>
                        <span className="shrink-0 font-mono text-[11px] text-muted">
                          {b.days_until === 0 ? "today" : b.days_until === 1 ? "tomorrow" : `in ${b.days_until} days`}
                        </span>
                      </li>
                    ))}
                  </ul>
                </Card>
              )}

              {brief.last_chat && (
                <Card title="Pick up where you left off">
                  <Link
                    href={`/reflect?chat=${encodeURIComponent(brief.last_chat.id)}`}
                    className="block rounded-xl border border-border-soft px-4 py-3 transition-colors hover:border-border hover:bg-raised"
                  >
                    <p className="truncate text-[14px] text-foreground">{brief.last_chat.title || "Untitled"}</p>
                    <p className="mt-0.5 font-mono text-[11px] text-faint">{relative(brief.last_chat.updated_at, now)}</p>
                  </Link>
                </Card>
              )}

              {brief.learned.count > 0 && (
                <Card title="Learned in the last day" action={<Link href="/memory?sort=newest" className={linkAction}>memory</Link>}>
                  <ul className="space-y-1.5">
                    {brief.learned.items.map((f) => (
                      <li key={f.id} className="text-[14px] text-foreground">
                        {f.fact}
                      </li>
                    ))}
                  </ul>
                  {brief.learned.count > brief.learned.items.length && (
                    <p className="mt-2 font-mono text-[11px] text-faint">
                      and {brief.learned.count - brief.learned.items.length} more
                    </p>
                  )}
                </Card>
              )}

              {(brief.review.pending_changes > 0 || brief.review.fading > 0) && (
                <Card title="Worth a look">
                  <div className="space-y-2">
                    {brief.review.pending_changes > 0 && (
                      <Link href="/memory/changes" className="flex items-center gap-2 text-[14px] text-foreground hover:underline">
                        <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden />
                        {brief.review.pending_changes === 1
                          ? "1 belief changed, check it"
                          : `${brief.review.pending_changes} beliefs changed, check them`}
                      </Link>
                    )}
                    {brief.review.fading > 0 && (
                      <Link href="/memory/fading" className="block text-[14px] text-muted hover:text-foreground hover:underline">
                        {brief.review.fading === 1 ? "1 memory is fading" : `${brief.review.fading} memories are fading`}
                      </Link>
                    )}
                  </div>
                </Card>
              )}

              {brief.reflection && (
                <Card title="Your week">
                  <p className="text-[14px] leading-relaxed text-foreground">{brief.reflection.summary}</p>
                </Card>
              )}
            </div>
          </div>
        </>
      )}
    </AppPage>
  );
}
