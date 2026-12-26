"use client";

/**
 * The decision journal. Write a decision down while the reasoning is fresh,
 * then look back when its review date comes: what was expected, next to what
 * happened. Calibration shows whether being sure meant being right.
 */

import { useEffect, useMemo, useState } from "react";
import { AppPage } from "@/components/app-page";
import {
  createDecision,
  deleteDecision,
  getDecisions,
  reviewDecision,
  updateDecision,
  type Calibration,
  type Decision,
  type DecisionRating,
} from "@/lib/api";
import { endOfLocalDay } from "@/lib/commitments";
import { shortDate } from "@/lib/memory-format";
import { confirmAction, toastError } from "@/components/feedback";
import { humanize } from "@/lib/errors";

const LOOK_BACK: { label: string; months: number | null }[] = [
  { label: "1 month", months: 1 },
  { label: "3 months", months: 3 },
  { label: "6 months", months: 6 },
  { label: "1 year", months: 12 },
  { label: "No date", months: null },
];

const RATINGS: { key: DecisionRating; label: string }[] = [
  { key: "better", label: "Better than expected" },
  { key: "as_expected", label: "About as expected" },
  { key: "worse", label: "Worse than expected" },
];

function monthsFromNow(n: number) {
  const d = new Date();
  d.setMonth(d.getMonth() + n);
  return endOfLocalDay(d);
}

const field =
  "w-full rounded-xl border border-border-soft bg-void px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30";
const label = "block text-[13px] text-muted";
const chip = (active: boolean) =>
  `rounded-full border px-3 py-1 text-[12px] transition-colors ${
    active ? "border-foreground bg-foreground text-void" : "border-border-soft text-muted hover:text-foreground"
  }`;
const smallAction =
  "font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground disabled:opacity-40";

function NewDecisionForm({ onCreated }: { onCreated: (d: Decision) => void }) {
  const [title, setTitle] = useState("");
  const [context, setContext] = useState("");
  const [options, setOptions] = useState("");
  const [expected, setExpected] = useState("");
  const [confidence, setConfidence] = useState(70);
  const [lookBack, setLookBack] = useState<number | null>(3);
  const [remember, setRemember] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!title.trim()) return;
    setBusy(true);
    setError(null);
    try {
      onCreated(
        await createDecision({
          title: title.trim(),
          context: context.trim() || undefined,
          options: options.trim() || undefined,
          expected: expected.trim() || undefined,
          confidence,
          review_at: lookBack ? monthsFromNow(lookBack).toISOString() : null,
          remember,
        })
      );
      setTitle("");
      setContext("");
      setOptions("");
      setExpected("");
      setConfidence(70);
    } catch (err) {
      setError(humanize(err, "Couldn't save that."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4 rounded-2xl border border-border-soft bg-surface p-5">
      <div>
        <label htmlFor="d-title" className={label}>
          What did you decide?
        </label>
        <input
          id="d-title"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="e.g. Take the Bengaluru offer"
          maxLength={300}
          className={`${field} mt-1.5`}
        />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <label htmlFor="d-context" className={label}>
            Why, and what was the situation?
          </label>
          <textarea id="d-context" value={context} onChange={(e) => setContext(e.target.value)} rows={3} className={`${field} mt-1.5 resize-none`} />
        </div>
        <div>
          <label htmlFor="d-options" className={label}>
            What else did you consider?
          </label>
          <textarea id="d-options" value={options} onChange={(e) => setOptions(e.target.value)} rows={3} className={`${field} mt-1.5 resize-none`} />
        </div>
      </div>
      <div>
        <label htmlFor="d-expected" className={label}>
          What do you expect to happen?
        </label>
        <input id="d-expected" value={expected} onChange={(e) => setExpected(e.target.value)} className={`${field} mt-1.5`} />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <label htmlFor="d-conf" className={label}>
            How sure are you? <span className="font-mono text-foreground">{confidence}%</span>
          </label>
          <input
            id="d-conf"
            type="range"
            min={0}
            max={100}
            step={5}
            value={confidence}
            onChange={(e) => setConfidence(Number(e.target.value))}
            className="mt-3 w-full accent-[var(--color-foreground)]"
          />
        </div>
        <div>
          <p className={label}>Look back in</p>
          <div className="mt-2 flex flex-wrap gap-1.5" role="group" aria-label="Look back in">
            {LOOK_BACK.map((o) => (
              <button key={o.label} type="button" aria-pressed={lookBack === o.months} onClick={() => setLookBack(o.months)} className={chip(lookBack === o.months)}>
                {o.label}
              </button>
            ))}
          </div>
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border-soft pt-4">
        <label className="flex items-center gap-2 text-[13px] text-muted">
          <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} className="accent-[var(--color-foreground)]" />
          Let Ember remember this decision when it gives advice
        </label>
        <button type="submit" disabled={!title.trim() || busy} className="rounded-xl bg-foreground px-4 py-2.5 text-[13px] font-medium text-void disabled:opacity-30">
          Save decision
        </button>
      </div>
      {error && <p className="text-[13px] text-muted">{error}</p>}
    </form>
  );
}

function ReviewForm({ d, onDone }: { d: Decision; onDone: (d: Decision) => void }) {
  const [outcome, setOutcome] = useState("");
  const [rating, setRating] = useState<DecisionRating | null>(null);
  const [lesson, setLesson] = useState("");
  const [remember, setRemember] = useState(true);
  const [busy, setBusy] = useState(false);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!rating) return;
    setBusy(true);
    try {
      onDone(await reviewDecision(d.id, { outcome: outcome.trim() || undefined, rating, lesson: lesson.trim() || undefined, remember_lesson: remember }));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={save} className="mt-4 space-y-3 border-t border-border-soft pt-4">
      <div>
        <label htmlFor={`o-${d.id}`} className={label}>
          What actually happened?
        </label>
        <textarea id={`o-${d.id}`} value={outcome} onChange={(e) => setOutcome(e.target.value)} rows={2} className={`${field} mt-1.5 resize-none`} />
      </div>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="How did it turn out">
        {RATINGS.map((r) => (
          <button key={r.key} type="button" aria-pressed={rating === r.key} onClick={() => setRating(r.key)} className={chip(rating === r.key)}>
            {r.label}
          </button>
        ))}
      </div>
      <div>
        <label htmlFor={`l-${d.id}`} className={label}>
          What would you tell yourself next time?
        </label>
        <input id={`l-${d.id}`} value={lesson} onChange={(e) => setLesson(e.target.value)} className={`${field} mt-1.5`} />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <label className="flex items-center gap-2 text-[13px] text-muted">
          <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} className="accent-[var(--color-foreground)]" />
          Remember the lesson
        </label>
        <button type="submit" disabled={!rating || busy} className="rounded-xl bg-foreground px-4 py-2 text-[13px] font-medium text-void disabled:opacity-30">
          Save
        </button>
      </div>
    </form>
  );
}

function DecisionCard({
  d,
  onChange,
  onRemove,
}: {
  d: Decision;
  onChange: (d: Decision) => void;
  onRemove: (id: string) => void;
}) {
  const [reviewing, setReviewing] = useState(d.due);
  const [busy, setBusy] = useState(false);
  const reviewed = d.status === "reviewed";

  async function remove() {
    const ok = await confirmAction({
      title: "Delete this decision?",
      body: "Anything Ember remembered from it is deleted too.",
      confirmLabel: "Delete",
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await deleteDecision(d.id);
      onRemove(d.id);
    } catch (e) {
      toastError(e, "Couldn't delete that decision. Try again.");
      setBusy(false);
    }
  }

  async function lookBackLater(months: number) {
    setBusy(true);
    try {
      onChange(await updateDecision(d.id, { review_at: monthsFromNow(months).toISOString() }));
      setReviewing(false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className={`rounded-2xl border bg-surface p-5 ${d.due ? "border-border" : "border-border-soft"}`}>
      <div className="flex items-start justify-between gap-3">
        <h3 className="text-[15px] font-medium text-foreground">{d.title}</h3>
        {d.confidence != null && <span className="shrink-0 font-mono text-[11px] text-faint">{d.confidence}% sure</span>}
      </div>
      <p className="mt-1 font-mono text-[11px] text-faint">
        decided {shortDate(d.created_at)}
        {!reviewed && d.review_at && ` · look back ${shortDate(d.review_at)}`}
        {reviewed && ` · looked back ${shortDate(d.reviewed_at)}`}
        {d.remembered && " · in memory"}
      </p>

      <dl className="mt-3 grid gap-3 text-[14px] sm:grid-cols-2">
        {d.context && (
          <div>
            <dt className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint">Why</dt>
            <dd className="mt-0.5 text-muted">{d.context}</dd>
          </div>
        )}
        {d.options && (
          <div>
            <dt className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint">Other options</dt>
            <dd className="mt-0.5 text-muted">{d.options}</dd>
          </div>
        )}
        {d.expected && (
          <div>
            <dt className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint">Expected</dt>
            <dd className="mt-0.5 text-foreground">{d.expected}</dd>
          </div>
        )}
        {reviewed && (
          <div>
            <dt className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint">
              What happened · {RATINGS.find((r) => r.key === d.outcome_rating)?.label.toLowerCase()}
            </dt>
            <dd className="mt-0.5 text-foreground">{d.outcome || "No notes."}</dd>
          </div>
        )}
      </dl>
      {reviewed && d.lesson && (
        <p className="mt-3 rounded-xl border border-border-soft px-4 py-2.5 text-[14px] text-foreground">
          <span className="mr-2 font-mono text-[10px] uppercase tracking-[0.2em] text-faint">Lesson</span>
          {d.lesson}
        </p>
      )}

      {!reviewed && reviewing && <ReviewForm d={d} onDone={(r) => { onChange(r); setReviewing(false); }} />}

      <div className="mt-4 flex flex-wrap items-center gap-4">
        {!reviewed && !reviewing && (
          <button type="button" onClick={() => setReviewing(true)} className={smallAction}>
            look back now
          </button>
        )}
        {!reviewed && reviewing && (
          <>
            <button type="button" disabled={busy} onClick={() => lookBackLater(1)} className={smallAction}>
              not yet, a month from now
            </button>
            {!d.due && (
              <button type="button" onClick={() => setReviewing(false)} className={smallAction}>
                cancel
              </button>
            )}
          </>
        )}
        <button type="button" disabled={busy} onClick={remove} className={`${smallAction} ml-auto`}>
          delete
        </button>
      </div>
    </article>
  );
}

function CalibrationCard({ c }: { c: Calibration }) {
  if (c.reviewed === 0) return null;
  const well = c.outcomes.better + c.outcomes.as_expected;
  return (
    <section className="rounded-2xl border border-border-soft bg-surface p-5">
      <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">How your decisions turned out</h2>
      <p className="mt-2 text-[15px] text-foreground">
        {well} of {c.reviewed} went as well as you expected or better.
      </p>
      <p className="mt-1 font-mono text-[11px] text-faint">
        {c.outcomes.better} better · {c.outcomes.as_expected} as expected · {c.outcomes.worse} worse
      </p>
      {c.bands.length > 0 && (
        <ul className="mt-4 space-y-1.5 text-[14px] text-muted">
          {c.bands.map((b) => (
            <li key={b.band}>
              When you were {b.label}: {b.went_well} of {b.count} went well.
            </li>
          ))}
        </ul>
      )}
      {c.reviewed < 5 && <p className="mt-3 text-[12px] text-faint">A handful of decisions says little yet. This gets clearer with more.</p>}
    </section>
  );
}

export default function DecisionsPage() {
  const [decisions, setDecisions] = useState<Decision[] | null>(null);
  const [calibration, setCalibration] = useState<Calibration | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [writing, setWriting] = useState(false);

  function load() {
    getDecisions()
      .then((r) => {
        setDecisions(r.decisions);
        setCalibration(r.calibration);
      })
      .catch(() => setError("Couldn't load your decisions."));
  }

  useEffect(() => {
    load();
  }, []);

  const groups = useMemo(() => {
    const list = decisions ?? [];
    return {
      due: list.filter((d) => d.due),
      open: list.filter((d) => d.status === "open" && !d.due),
      reviewed: list.filter((d) => d.status === "reviewed"),
    };
  }, [decisions]);

  const replace = (d: Decision) => {
    setDecisions((prev) => prev && prev.map((x) => (x.id === d.id ? d : x)));
    if (d.status === "reviewed") load(); // calibration changed
  };
  const remove = (id: string) => {
    setDecisions((prev) => prev && prev.filter((x) => x.id !== id));
    load();
  };

  const showForm = writing || decisions?.length === 0;

  return (
    <AppPage
      eyebrow="Decisions"
      title="Decision journal"
      actions={
        !showForm && decisions ? (
          <button type="button" onClick={() => setWriting(true)} className="rounded-xl bg-foreground px-4 py-2.5 text-[13px] font-medium text-void">
            Write one down
          </button>
        ) : null
      }
    >
      <p className="max-w-2xl text-[14px] text-muted">
        Hindsight rewrites why we chose what we chose. Write a decision down while the reasoning is fresh, and Ember
        brings it back when it&apos;s time to see how it turned out.
      </p>

      {error && <p className="mt-6 text-[14px] text-muted">{error}</p>}
      {!error && decisions === null && <p className="mt-6 font-mono text-[12px] text-faint">Loading</p>}

      {showForm && (
        <div className="mt-6">
          <NewDecisionForm
            onCreated={(d) => {
              setDecisions((prev) => [d, ...(prev ?? [])]);
              setWriting(false);
            }}
          />
        </div>
      )}

      {decisions && decisions.length > 0 && (
        <div className="mt-8 space-y-10">
          {calibration && <CalibrationCard c={calibration} />}
          {(
            [
              ["due", "Time to look back", groups.due],
              ["open", "Coming up", groups.open],
              ["reviewed", "Looked back on", groups.reviewed],
            ] as [string, string, Decision[]][]
          )
            .filter(([, , list]) => list.length > 0)
            .map(([key, title, list]) => (
              <section key={key} aria-labelledby={`dec-${key}`}>
                <h2 id={`dec-${key}`} className="flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.2em] text-faint">
                  {key === "due" && <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden />}
                  {title} · {list.length}
                </h2>
                <div className="mt-3 space-y-3">
                  {list.map((d) => (
                    <DecisionCard key={d.id} d={d} onChange={replace} onRemove={remove} />
                  ))}
                </div>
              </section>
            ))}
        </div>
      )}
    </AppPage>
  );
}
