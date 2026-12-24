"use client";

/**
 * The welcome steps a new account goes through once: what to call the user,
 * what they do, what's on their plate, and how they like replies. The answers
 * give Ember something to work with on day one, and the last step shows
 * exactly what it took from them, each item removable on the spot.
 *
 * Everything is optional, and "Skip for now" is on every step. Accounts that
 * already have chats or memories are sent straight to Today.
 */

import Link from "next/link";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import {
  completeOnboarding,
  deleteMemoryFact,
  getOnboarding,
  getOnboardingLearned,
  resolveLoop,
  skipOnboarding,
  type OnboardingResult,
} from "@/lib/api";

const STYLE_CHOICES = [
  "Short and direct",
  "Detailed, with the reasoning",
  "Warm and encouraging",
  "Push back when I'm wrong",
  "Hinglish is fine",
];

const STEPS = 4;

const inputClass =
  "w-full rounded-xl border border-border-soft bg-raised px-4 py-3 text-[15px] text-foreground outline-none transition-colors placeholder:text-faint focus:border-foreground/40";

function composeStyle(chosen: string[], extra: string) {
  const parts = chosen.map((c) => c.replace(/\.$/, ""));
  const tail = extra.trim();
  return [parts.length ? parts.join(". ") + "." : "", tail].filter(Boolean).join(" ");
}

export default function WelcomePage() {
  const router = useRouter();
  const { data: session } = useSession();
  const [checked, setChecked] = useState(false);
  const [step, setStep] = useState(0);
  // null until the user types: until then, offer the name we already know.
  const [name, setName] = useState<string | null>(null);
  const [work, setWork] = useState("");
  const [focus, setFocus] = useState("");
  const [styles, setStyles] = useState<string[]>([]);
  const [extraStyle, setExtraStyle] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<OnboardingResult | null>(null);
  const [removed, setRemoved] = useState<Set<string>>(new Set());

  // Already onboarded (or an existing user): nothing to do here.
  useEffect(() => {
    getOnboarding()
      .then((s) => {
        if (s.done) {
          router.replace("/today");
          return;
        }
        if (s.display_name) setName(s.display_name);
        setChecked(true);
      })
      .catch(() => setChecked(true)); // can't tell: let them through rather than block
  }, [router]);

  // Ember reads the answers in the background; show what it learns as it lands.
  const extracting = result?.extracting ?? false;
  useEffect(() => {
    if (!extracting) return;
    let polls = 0;
    const timer = setInterval(() => {
      polls += 1;
      getOnboardingLearned()
        .then((l) => {
          setResult((r) => (r ? { ...r, ...l } : r));
          if (!l.extracting) clearInterval(timer);
        })
        .catch(() => {});
      if (polls >= 60) {
        // Three minutes: stop asking; whatever lands later is in Memory.
        clearInterval(timer);
        setResult((r) => (r ? { ...r, extracting: false } : r));
      }
    }, 3000);
    return () => clearInterval(timer);
  }, [extracting]);

  // Google accounts come with a name; offer the first one.
  const sessionName = session?.user?.name?.split(" ")[0] ?? "";
  const shownName = name ?? sessionName;

  async function skip() {
    try {
      await skipOnboarding();
    } catch {
      /* the steps will show again next time; still let them in now */
    }
    router.replace("/today");
  }

  async function finish() {
    setSaving(true);
    setError(null);
    try {
      const r = await completeOnboarding({
        display_name: shownName,
        work,
        focus,
        reply_style: composeStyle(styles, extraStyle),
      });
      setResult(r);
      setStep(STEPS);
    } catch {
      setError("Couldn't save that. Check that Ember's backend is running, then try again.");
    } finally {
      setSaving(false);
    }
  }

  function next() {
    if (step < STEPS - 1) setStep(step + 1);
    else finish();
  }

  async function removeFact(id: string) {
    try {
      await deleteMemoryFact(id);
      setRemoved((s) => new Set(s).add(id));
    } catch {
      /* leave it listed so the user can try again */
    }
  }

  async function removeCommitment(id: string) {
    try {
      await resolveLoop(id, "dropped");
      setRemoved((s) => new Set(s).add(id));
    } catch {
      /* leave it listed */
    }
  }

  // Enter moves on from a one-line field; Ctrl/Cmd+Enter from a text area.
  const onKey = (multiline: boolean) => (e: React.KeyboardEvent) => {
    if (e.key !== "Enter") return;
    if (multiline && !(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    next();
  };

  if (!checked) return <div className="min-h-[100dvh] bg-background" />;

  return (
    <div className="flex min-h-[100dvh] items-center justify-center bg-background px-4 py-12">
      <div className="w-full max-w-xl">
        <div className="mb-8 flex items-center justify-between">
          <span className="relative grid h-8 w-8 place-items-center" aria-hidden>
            <span className="absolute h-2.5 w-2.5 rounded-full bg-ember-amber" />
            <span className="absolute h-8 w-8 rounded-full border border-ember-amber/25" />
          </span>
          {step < STEPS && (
            <span className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">
              Step {step + 1} of {STEPS}
            </span>
          )}
        </div>

        <div className="rounded-2xl border border-border-soft bg-surface p-8 sm:p-10">
          {step === 0 && (
            <Step
              title="Welcome to Ember"
              lead="A few quick questions, so Ember isn't a stranger on day one. Every one is optional."
              label="What should Ember call you?"
            >
              <input
                autoFocus
                value={shownName}
                onChange={(e) => setName(e.target.value)}
                onKeyDown={onKey(false)}
                maxLength={60}
                placeholder="Your name or a nickname"
                className={inputClass}
              />
            </Step>
          )}

          {step === 1 && (
            <Step
              title="What do you do?"
              lead="Work, study, or whatever fills your days. Ember uses this to make its answers fit you."
              label="About you"
            >
              <textarea
                autoFocus
                value={work}
                onChange={(e) => setWork(e.target.value)}
                onKeyDown={onKey(true)}
                rows={4}
                maxLength={1000}
                placeholder="e.g. I'm a final-year CS student, interning at a fintech startup."
                className={`${inputClass} resize-none`}
              />
            </Step>
          )}

          {step === 2 && (
            <Step
              title="What's on your plate right now?"
              lead="Projects, deadlines, things you've been meaning to do. Plans with a date become commitments Ember can bring up when they're due."
              label="Right now"
            >
              <textarea
                autoFocus
                value={focus}
                onChange={(e) => setFocus(e.target.value)}
                onKeyDown={onKey(true)}
                rows={4}
                maxLength={1000}
                placeholder="e.g. Finishing my thesis draft by Friday, and preparing for interviews next month."
                className={`${inputClass} resize-none`}
              />
            </Step>
          )}

          {step === 3 && (
            <Step
              title="How should Ember reply?"
              lead="Pick any that fit. You can change this later in Settings."
              label="Reply style"
            >
              <div className="flex flex-wrap gap-2">
                {STYLE_CHOICES.map((c) => {
                  const on = styles.includes(c);
                  return (
                    <button
                      key={c}
                      type="button"
                      aria-pressed={on}
                      onClick={() => setStyles((s) => (on ? s.filter((x) => x !== c) : [...s, c]))}
                      className={`rounded-full border px-3.5 py-1.5 text-[13px] transition-colors ${
                        on
                          ? "border-foreground bg-foreground text-void"
                          : "border-border-soft text-muted hover:border-foreground/40 hover:text-foreground"
                      }`}
                    >
                      {c}
                    </button>
                  );
                })}
              </div>
              <textarea
                value={extraStyle}
                onChange={(e) => setExtraStyle(e.target.value)}
                onKeyDown={onKey(true)}
                rows={2}
                maxLength={300}
                placeholder="Anything else? e.g. Use examples from cricket."
                className={`${inputClass} mt-4 resize-none`}
              />
            </Step>
          )}

          {step === STEPS && result && (
            <Done result={result} removed={removed} onRemoveFact={removeFact} onRemoveCommitment={removeCommitment} />
          )}

          {error && (
            <p role="alert" className="mt-5 text-[13px] text-muted">
              {error}
            </p>
          )}

          {step < STEPS ? (
            <div className="mt-8 flex items-center justify-between gap-3">
              <button
                type="button"
                onClick={skip}
                disabled={saving}
                className="text-[13px] text-faint underline-offset-4 transition-colors hover:text-foreground hover:underline disabled:opacity-40"
              >
                Skip for now
              </button>
              <div className="flex items-center gap-2">
                {step > 0 && (
                  <button
                    type="button"
                    onClick={() => setStep(step - 1)}
                    disabled={saving}
                    className="rounded-xl px-4 py-2.5 text-[14px] text-muted transition-colors hover:text-foreground disabled:opacity-40"
                  >
                    Back
                  </button>
                )}
                <button
                  type="button"
                  onClick={next}
                  disabled={saving}
                  className="flex items-center gap-2 rounded-xl bg-foreground px-5 py-2.5 text-[14px] font-medium text-void disabled:opacity-60"
                >
                  {saving && <span className="h-1.5 w-1.5 animate-flicker rounded-full bg-ember-amber" aria-hidden />}
                  {saving ? "Saving…" : step === STEPS - 1 ? "Finish" : "Continue"}
                </button>
              </div>
            </div>
          ) : (
            <div className="mt-8 flex justify-end">
              <button
                type="button"
                onClick={() => router.replace("/today")}
                className="rounded-xl bg-foreground px-5 py-2.5 text-[14px] font-medium text-void"
              >
                Go to Today
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function Step({
  title,
  lead,
  label,
  children,
}: {
  title: string;
  lead: string;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div>
      <h1 className="font-display text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">{title}</h1>
      <p className="mt-2 text-[14px] leading-relaxed text-muted">{lead}</p>
      <p className="mb-2 mt-7 font-mono text-[11px] uppercase tracking-[0.2em] text-faint">{label}</p>
      {children}
    </div>
  );
}

function Done({
  result,
  removed,
  onRemoveFact,
  onRemoveCommitment,
}: {
  result: OnboardingResult;
  removed: Set<string>;
  onRemoveFact: (id: string) => void;
  onRemoveCommitment: (id: string) => void;
}) {
  const facts = result.facts.filter((f) => !removed.has(f.id));
  const loops = result.commitments.filter((c) => !removed.has(c.id));
  const nothing = facts.length === 0 && loops.length === 0 && !result.extracting;

  return (
    <div>
      <h1 className="font-display text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
        {result.display_name ? `All set, ${result.display_name}` : "All set"}
      </h1>

      {result.memory_paused ? (
        <p className="mt-2 text-[14px] leading-relaxed text-muted">
          Memory is paused, so Ember didn&apos;t keep any of that as a memory. Your name and reply style are saved as
          settings. You can turn memory back on in <Link href="/privacy" className="underline underline-offset-4">Privacy</Link>.
        </p>
      ) : nothing ? (
        <p className="mt-2 text-[14px] leading-relaxed text-muted">
          Nothing to remember yet. Ember will pick things up as you chat.
        </p>
      ) : (
        <p className="mt-2 text-[14px] leading-relaxed text-muted">
          Here&apos;s what Ember took from that. Remove anything it got wrong.
        </p>
      )}

      {result.extracting && !result.memory_paused && (
        <p className="mt-4 flex items-center gap-2 text-[13px] text-muted" aria-live="polite">
          <span className="h-1.5 w-1.5 shrink-0 animate-flicker rounded-full bg-ember-amber" aria-hidden />
          Still reading your answers. This can take a minute; you can go on to Today and it will keep going.
        </p>
      )}

      {facts.length > 0 && (
        <List title="Remembered">
          {facts.map((f) => (
            <Item key={f.id} text={f.fact} onRemove={() => onRemoveFact(f.id)} />
          ))}
        </List>
      )}

      {loops.length > 0 && (
        <List title="Commitments">
          {loops.map((c) => (
            <Item
              key={c.id}
              text={c.due_hint ? `${c.description} (${c.due_hint})` : c.description}
              onRemove={() => onRemoveCommitment(c.id)}
            />
          ))}
        </List>
      )}

      {result.reply_style && (
        <List title="Reply style">
          <li className="py-2 text-[14px] text-foreground">{result.reply_style}</li>
        </List>
      )}

      <p className="mt-6 text-[13px] leading-relaxed text-faint">
        Everything Ember remembers is in <Link href="/memory" className="underline underline-offset-4 hover:text-foreground">Memory</Link>,
        where you can correct or delete it. Pause memory or block topics in{" "}
        <Link href="/privacy" className="underline underline-offset-4 hover:text-foreground">Privacy</Link>.
      </p>
    </div>
  );
}

function List({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="mt-6">
      <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">{title}</p>
      <ul className="mt-2 divide-y divide-border-soft">{children}</ul>
    </div>
  );
}

function Item({ text, onRemove }: { text: string; onRemove: () => void }) {
  return (
    <li className="flex items-start justify-between gap-3 py-2">
      <span className="text-[14px] text-foreground">{text}</span>
      <button
        type="button"
        onClick={onRemove}
        className="shrink-0 font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground"
      >
        remove
      </button>
    </li>
  );
}
