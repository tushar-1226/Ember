"use client";

/**
 * The Privacy Center: what Ember keeps, where it goes, and what it must not
 * learn. The two controls (pause, blocked topics) are enforced by the
 * extractor on the server, not just hidden here.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { AppPage } from "@/components/app-page";
import { RetentionRules } from "@/components/retention-rules";
import {
  clearAllMemory,
  deleteMemoryFact,
  exportUserData,
  forgetTopic,
  getPrivacy,
  getSemanticMemories,
  getTopicMatches,
  savePrivacySettings,
  type PrivacySummary,
  type SemanticMemory,
  type TopicMatches,
} from "@/lib/api";
import { shortDate } from "@/lib/memory-format";

function Section({ title, intro, children }: { title: string; intro?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-2xl border border-border-soft bg-surface p-6">
      <h2 className="text-[16px] font-medium text-foreground">{title}</h2>
      {intro && <p className="mt-1 max-w-2xl text-[14px] text-muted">{intro}</p>}
      <div className="mt-5">{children}</div>
    </section>
  );
}

function total(m: TopicMatches) {
  return m.facts.length + m.workflows.length + m.commitments.length + (m.notes?.length ?? 0);
}

export default function PrivacyPage() {
  const [data, setData] = useState<PrivacySummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [topic, setTopic] = useState("");
  const [pending, setPending] = useState<{ topic: string; matches: TopicMatches } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [recent, setRecent] = useState<SemanticMemory[] | null>(null);
  const [categories, setCategories] = useState<string[]>([]);
  const [exporting, setExporting] = useState(false);

  function load() {
    getPrivacy()
      .then(setData)
      .catch(() => setError("Couldn't load your privacy settings."));
  }

  useEffect(() => {
    load();
    getSemanticMemories()
      .then((m) => {
        setRecent(
          [...m]
            .sort((a, b) => new Date(b.timestamp ?? 0).getTime() - new Date(a.timestamp ?? 0).getTime())
            .slice(0, 8)
        );
        setCategories(Array.from(new Set(m.map((x) => (x.category || "").trim().toLowerCase()).filter(Boolean))).sort());
      })
      .catch(() => setRecent([]));
  }, []);

  async function setPaused(paused: boolean) {
    if (!data) return;
    setSaving(true);
    try {
      const settings = await savePrivacySettings({ memory_paused: paused });
      setData({ ...data, settings });
    } catch {
      setNotice("Couldn't save that. Try again.");
    } finally {
      setSaving(false);
    }
  }

  async function saveTopics(topics: string[]) {
    if (!data) return;
    const settings = await savePrivacySettings({ blocked_topics: topics });
    setData({ ...data, settings });
  }

  async function saveRetention(rules: Record<string, number>) {
    if (!data) return;
    const settings = await savePrivacySettings({ category_retention: rules });
    setData({ ...data, settings });
  }

  async function addTopic(e: React.FormEvent) {
    e.preventDefault();
    const t = topic.trim();
    if (!t || !data) return;
    setSaving(true);
    setNotice(null);
    try {
      await saveTopics([...data.settings.blocked_topics, t]);
      setTopic("");
      // Blocking stops new memories; offer to remove the ones already kept.
      const matches = await getTopicMatches(t);
      setPending(total(matches) > 0 ? { topic: t, matches } : null);
    } catch {
      setNotice("Couldn't save that topic.");
    } finally {
      setSaving(false);
    }
  }

  async function removeTopic(t: string) {
    if (!data) return;
    setSaving(true);
    try {
      await saveTopics(data.settings.blocked_topics.filter((x) => x !== t));
    } finally {
      setSaving(false);
    }
  }

  async function forgetPending() {
    if (!pending) return;
    setSaving(true);
    try {
      const r = await forgetTopic(pending.topic);
      setNotice(
        `Forgot ${r.facts} ${r.facts === 1 ? "memory" : "memories"}` +
          (r.workflows ? `, ${r.workflows} workflow${r.workflows === 1 ? "" : "s"}` : "") +
          (r.commitments ? `, ${r.commitments} commitment${r.commitments === 1 ? "" : "s"}` : "") +
          (r.notes ? `, ${r.notes} meeting note${r.notes === 1 ? "" : "s"}` : "") +
          ` about "${pending.topic}".`
      );
      setPending(null);
      setRecent((prev) => prev && prev.filter((m) => !pending.matches.facts.some((f) => f.id === m.id)));
      load();
    } catch {
      setNotice("Couldn't forget those. Try again.");
    } finally {
      setSaving(false);
    }
  }

  async function forgetOne(id: string) {
    try {
      await deleteMemoryFact(id);
      setRecent((prev) => prev && prev.filter((m) => m.id !== id));
      load();
    } catch {
      /* stays listed */
    }
  }

  async function download() {
    setExporting(true);
    try {
      const blob = await exportUserData();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "ember-export.json";
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      setNotice("Couldn't prepare the export.");
    } finally {
      setExporting(false);
    }
  }

  async function wipe() {
    const typed = prompt('This deletes every memory Ember has about you. Chats stay. Type "forget" to confirm.');
    if (typed?.trim().toLowerCase() !== "forget") return;
    try {
      await clearAllMemory();
      setNotice("All memories deleted.");
      setRecent([]);
      load();
    } catch {
      setNotice("Couldn't delete your memories.");
    }
  }

  const paused = data?.settings.memory_paused ?? false;
  const c = data?.counts;

  return (
    <AppPage eyebrow="Privacy" title="Your data, your rules">
      <p className="max-w-2xl text-[14px] text-muted">
        Everything Ember keeps about you, where it goes, and how to stop it learning something.
      </p>

      {error && <p className="mt-6 text-[14px] text-muted">{error}</p>}
      {notice && (
        <p role="status" className="mt-6 rounded-xl border border-border bg-surface px-4 py-3 text-[14px] text-foreground">
          {notice}
        </p>
      )}

      {data && c && (
        <div className="mt-8 space-y-5">
          <Section
            title="Learning from chats"
            intro="While learning is paused, Ember still answers with what it already knows, but keeps nothing new from what you say. For a single private conversation, use a temporary chat instead."
          >
            <div className="flex flex-wrap items-center gap-4">
              <button
                type="button"
                role="switch"
                aria-checked={!paused}
                disabled={saving}
                onClick={() => setPaused(!paused)}
                className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors disabled:opacity-50 ${
                  paused ? "border-border bg-raised" : "border-foreground bg-foreground"
                }`}
              >
                <span
                  className={`absolute top-0.5 h-4 w-4 rounded-full transition-all ${
                    paused ? "left-0.5 bg-faint" : "left-[22px] bg-void"
                  }`}
                />
                <span className="sr-only">Learn from my chats</span>
              </button>
              <p className="text-[14px] text-foreground">
                {paused ? "Paused. Ember isn't learning anything new." : "On. Ember learns from what you tell it."}
              </p>
              <Link href="/reflect?temp=1" className="font-mono text-[11px] text-faint underline-offset-4 hover:text-foreground hover:underline">
                start a temporary chat
              </Link>
            </div>
          </Section>

          <Section
            title="Never remember"
            intro="Topics Ember must never keep, like a health condition or a past relationship. Anything that mentions one is dropped before it is stored, even if the model picks it up."
          >
            <form onSubmit={addTopic} className="flex gap-2">
              <input
                value={topic}
                onChange={(e) => setTopic(e.target.value)}
                placeholder="e.g. therapy, my ex, salary"
                aria-label="Topic to never remember"
                maxLength={60}
                className="w-full max-w-sm rounded-xl border border-border-soft bg-void px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30"
              />
              <button
                type="submit"
                disabled={!topic.trim() || saving}
                className="shrink-0 rounded-xl bg-foreground px-4 py-2.5 text-[13px] font-medium text-void disabled:opacity-30"
              >
                Add
              </button>
            </form>
            {data.settings.blocked_topics.length > 0 ? (
              <ul className="mt-4 flex flex-wrap gap-2">
                {data.settings.blocked_topics.map((t) => (
                  <li key={t} className="flex items-center gap-2 rounded-full border border-border px-3 py-1 text-[13px] text-foreground">
                    {t}
                    <button
                      type="button"
                      disabled={saving}
                      onClick={() => removeTopic(t)}
                      aria-label={`Stop blocking ${t}`}
                      className="text-faint hover:text-foreground"
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="mt-4 text-[13px] text-faint">No blocked topics.</p>
            )}

            {pending && (
              <div className="mt-5 rounded-xl border border-border bg-void p-4">
                <p className="text-[14px] text-foreground">
                  Ember already has {total(pending.matches)} {total(pending.matches) === 1 ? "thing" : "things"} that mention
                  &ldquo;{pending.topic}&rdquo;. Forget them too?
                </p>
                <ul className="mt-3 max-h-48 space-y-1 overflow-y-auto text-[13px] text-muted" data-lenis-prevent>
                  {[
                    ...pending.matches.facts,
                    ...pending.matches.workflows,
                    ...pending.matches.commitments,
                    ...(pending.matches.notes ?? []),
                  ].map((m) => (
                    <li key={m.id} className="truncate">
                      {m.text}
                    </li>
                  ))}
                </ul>
                <div className="mt-4 flex gap-2">
                  <button
                    type="button"
                    disabled={saving}
                    onClick={forgetPending}
                    className="rounded-full bg-foreground px-3 py-1 text-[12px] font-medium text-void disabled:opacity-40"
                  >
                    Forget them
                  </button>
                  <button
                    type="button"
                    onClick={() => setPending(null)}
                    className="rounded-full border border-border-soft px-3 py-1 text-[12px] text-muted hover:text-foreground"
                  >
                    Keep them
                  </button>
                </div>
              </div>
            )}
          </Section>

          <Section
            title="Keep for a while"
            intro="Some memories should only last so long. Choose a category and how long to keep it; Ember then forgets each memory in it that long after learning it. To date a single memory, use expire on the Memory page."
          >
            <RetentionRules
              rules={data.settings.category_retention ?? {}}
              categories={categories}
              onSave={saveRetention}
            />
          </Section>

          <Section
            title="What Ember keeps"
            intro={data.oldest_memory ? `Since ${shortDate(data.oldest_memory)}.` : "Nothing yet."}
          >
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
              {[
                ["Memories", c.facts, "/memory"],
                ["Past versions", c.past_versions, "/memory/changes"],
                ["People", c.people, "/people"],
                ["Commitments", c.commitments, "/commitments"],
                ["Decisions", c.decisions, "/decisions"],
                ["Check-ins", c.checkins, "/wellbeing"],
                ["Weekly reviews", c.reviews, "/review"],
                ["Calendars", c.calendars, "/settings#calendar"],
                ["Meeting notes", c.meeting_notes ?? 0, "/today"],
                ["Workflows", c.workflows, null],
                ["Chats", c.chats, "/reflect"],
                ["Messages", c.messages, null],
                ["Files", c.files, null],
                ["Integrations", c.integrations, "/flower/dashboard"],
                ["API keys", c.api_keys, "/settings"],
              ].map(([label, n, href]) => {
                const body = (
                  <>
                    <dt className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint">{label}</dt>
                    <dd className="mt-1 text-[20px] text-foreground">{n}</dd>
                  </>
                );
                return href ? (
                  <Link
                    key={label as string}
                    href={href as string}
                    className="rounded-xl border border-border-soft px-4 py-3 transition-colors hover:border-border hover:bg-raised"
                  >
                    {body}
                  </Link>
                ) : (
                  <div key={label as string} className="rounded-xl border border-border-soft px-4 py-3">
                    {body}
                  </div>
                );
              })}
            </dl>
          </Section>

          <Section title="Where your data goes" intro="Read from this server's live configuration.">
            <dl className="space-y-3">
              {data.processing.map((p) => (
                <div key={p.what} className="grid gap-1 sm:grid-cols-[140px_1fr]">
                  <dt className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">{p.what}</dt>
                  <dd className="text-[14px] text-foreground">{p.detail}</dd>
                </div>
              ))}
            </dl>
          </Section>

          <Section title="Recently learned" intro="The newest things Ember kept, and the chat each came from.">
            {recent === null && <p className="font-mono text-[12px] text-faint">Loading</p>}
            {recent?.length === 0 && <p className="text-[14px] text-muted">Nothing yet.</p>}
            <ul className="space-y-2">
              {recent?.map((m) => (
                <li key={m.id} className="flex items-start gap-3 rounded-xl border border-border-soft px-4 py-2.5">
                  <div className="min-w-0 flex-1">
                    <p className="text-[14px] text-foreground">{m.fact}</p>
                    <p className="mt-0.5 font-mono text-[11px] text-faint">
                      {shortDate(m.timestamp)}
                      {m.session_id && (
                        <>
                          {" · "}
                          <Link href={`/reflect?chat=${encodeURIComponent(m.session_id)}`} className="underline-offset-4 hover:text-muted hover:underline">
                            source chat
                          </Link>
                        </>
                      )}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => forgetOne(m.id)}
                    className="shrink-0 font-mono text-[10px] uppercase tracking-widest text-faint hover:text-foreground"
                  >
                    forget
                  </button>
                </li>
              ))}
            </ul>
          </Section>

          <Section title="Take it with you, or start over">
            <div className="flex flex-wrap gap-3">
              <button
                type="button"
                disabled={exporting}
                onClick={download}
                className="rounded-xl border border-border px-4 py-2.5 text-[13px] text-foreground hover:bg-raised disabled:opacity-40"
              >
                {exporting ? "Preparing" : "Download all my data"}
              </button>
              <button
                type="button"
                onClick={wipe}
                className="rounded-xl border border-border-soft px-4 py-2.5 text-[13px] text-muted hover:border-border hover:text-foreground"
              >
                Delete all memories
              </button>
              <Link
                href="/settings"
                className="rounded-xl border border-border-soft px-4 py-2.5 text-[13px] text-muted hover:border-border hover:text-foreground"
              >
                Delete my account
              </Link>
            </div>
          </Section>
        </div>
      )}
    </AppPage>
  );
}
