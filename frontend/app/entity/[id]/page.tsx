"use client";

/**
 * One entity's page: who or what it is to the user, how it relates to others,
 * every fact that mentions it (past versions too), and the commitments,
 * decisions, meetings and chats it comes up in. The user can rename it, change
 * its kind, merge another entity into it, take a fact off it, or remove it
 * from the graph (its facts stay). Built by backend/agent/entities.py.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { AppPage } from "@/components/app-page";
import {
  deleteEntity,
  getEntities,
  getEntity,
  getEntitySummary,
  mergeEntity,
  unlinkEntityFact,
  updateEntity,
  type EntityDetail,
  type EntityKind,
  type EntitySummary,
} from "@/lib/api";
import { parseUtc, shortDate } from "@/lib/memory-format";
import { confirmAction } from "@/components/feedback";
import { humanize } from "@/lib/errors";

const KINDS: EntityKind[] = ["person", "place", "org", "project", "thing", "topic"];
const KIND_LABEL: Record<EntityKind, string> = {
  person: "Person",
  place: "Place",
  org: "Organisation",
  project: "Project",
  thing: "Thing",
  topic: "Topic",
};

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="rounded-2xl border border-border-soft bg-surface p-5">
      <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">{title}</h2>
      <div className="mt-3">{children}</div>
    </section>
  );
}

const action =
  "font-mono text-[11px] text-faint underline-offset-4 transition-colors hover:text-foreground hover:underline disabled:opacity-40";

export default function EntityPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [e, setE] = useState<EntityDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [summary, setSummary] = useState<string | null | undefined>(undefined);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState("");
  const [merging, setMerging] = useState(false);
  const [mergeQuery, setMergeQuery] = useState("");
  const [mergeHits, setMergeHits] = useState<EntitySummary[]>([]);

  function load() {
    getEntity(id)
      .then((d) => {
        setE(d);
        setName(d.name);
      })
      .catch(() => setError("Ember doesn't know this one, or it was merged into another."));
    getEntitySummary(id)
      .then((r) => setSummary(r.summary))
      .catch(() => setSummary(null));
  }

  useEffect(load, [id]);

  const searching = merging && mergeQuery.trim().length >= 2;

  useEffect(() => {
    if (!searching) return;
    const t = setTimeout(() => {
      getEntities(mergeQuery.trim())
        .then((list) => setMergeHits(list.filter((x) => x.id !== id).slice(0, 6)))
        .catch(() => setMergeHits([]));
    }, 250);
    return () => clearTimeout(t);
  }, [searching, mergeQuery, id]);

  async function run(fn: () => Promise<void>, done?: string) {
    setBusy(true);
    setNotice(null);
    try {
      await fn();
      if (done) setNotice(done);
    } catch (err) {
      setNotice(humanize(err, "Couldn't do that. Try again."));
    } finally {
      setBusy(false);
    }
  }

  if (error) {
    return (
      <AppPage eyebrow="Memory" title="Not found">
        <p className="text-[14px] text-muted">{error}</p>
        <Link href="/memory/graph" className="mt-4 inline-block text-[14px] text-foreground underline-offset-4 hover:underline">
          Back to the graph
        </Link>
      </AppPage>
    );
  }
  if (!e) {
    return (
      <AppPage eyebrow="Memory" title="Loading">
        <div className="h-40 rounded-2xl border border-border-soft bg-surface" aria-busy="true" />
      </AppPage>
    );
  }

  const current = e.facts.filter((f) => f.status === "active");
  const past = e.facts.filter((f) => f.status !== "active");
  const rels = e.relations.filter((r) => r.current);
  const oldRels = e.relations.filter((r) => !r.current);

  return (
    <AppPage
      eyebrow={KIND_LABEL[e.kind] ?? "Entity"}
      title={e.name}
      actions={
        <div className="flex flex-wrap items-center gap-4">
          <Link href={`/memory/graph?entity=${encodeURIComponent(e.id)}`} className={action}>
            see in graph
          </Link>
          {e.kind === "person" && (
            <Link href={`/people/${encodeURIComponent(e.key)}`} className={action}>
              people page
            </Link>
          )}
        </div>
      }
    >
      {notice && (
        <p role="status" className="mb-4 rounded-xl border border-border bg-surface px-4 py-3 text-[14px] text-foreground">
          {notice}
        </p>
      )}

      <div className="space-y-4">
        <section className="rounded-2xl border border-border-soft bg-surface p-5">
          {summary === undefined ? (
            <p className="font-mono text-[12px] text-faint">Writing a summary</p>
          ) : summary ? (
            <p className="max-w-3xl text-[15px] leading-relaxed text-foreground">{summary}</p>
          ) : (
            <p className="text-[14px] text-muted">
              {current.length ? "No summary right now." : "No current memories mention this."}
            </p>
          )}
          {e.person && (e.person.relation || e.person.birthday || e.person.drifting) && (
            <p className="mt-3 flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-faint">
              {e.person.relation && <span>your {e.person.relation}</span>}
              {e.person.birthday && (
                <span>birthday {e.person.birthday.days_until === 0 ? "today" : `in ${e.person.birthday.days_until} days`}</span>
              )}
              {e.person.drifting && <span>hasn&apos;t come up in a while</span>}
            </p>
          )}
          {e.aliases.length > 0 && (
            <ul className="mt-3 flex flex-wrap gap-1.5" aria-label="Also known as">
              {e.aliases.map((a) => (
                <li key={a} className="flex items-center gap-1.5 rounded-full border border-border-soft px-2.5 py-0.5 text-[12px] text-muted">
                  {a}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => run(async () => setE({ ...e, ...(await updateEntity(e.id, { remove_alias: a })) }))}
                    aria-label={`Not the same as ${a}`}
                    className="text-faint hover:text-foreground"
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        {(rels.length > 0 || oldRels.length > 0) && (
          <Section title="Connections">
            <ul className="space-y-1.5 text-[14px]">
              {rels.map((r) => {
                const other = r.subject.id === e.id ? r.object : r.subject;
                return (
                  <li key={r.id} className="text-foreground">
                    {r.text}
                    {other.id && other.id !== e.id && (
                      <Link href={`/entity/${encodeURIComponent(other.id)}`} className={`ml-2 ${action}`}>
                        open {other.name}
                      </Link>
                    )}
                  </li>
                );
              })}
              {oldRels.map((r) => (
                <li key={r.id} className="text-faint line-through decoration-faint/50">
                  {r.text}
                </li>
              ))}
            </ul>
          </Section>
        )}

        <Section title={`What Ember knows (${current.length})`}>
          {current.length === 0 ? (
            <p className="text-[14px] text-muted">Nothing current.</p>
          ) : (
            <ul className="space-y-2">
              {current.map((f) => (
                <li key={f.id} className="flex items-baseline gap-3">
                  <span className="w-16 shrink-0 font-mono text-[11px] text-faint">{shortDate(parseUtc(f.learned)?.toISOString())}</span>
                  <span className="min-w-0 flex-1 text-[14px] text-foreground">{f.fact}</span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      run(async () => {
                        await unlinkEntityFact(e.id, f.id);
                        setE({ ...e, facts: e.facts.filter((x) => x.id !== f.id) });
                      }, `Taken off ${e.name}. The memory itself is kept.`)
                    }
                    className={action}
                    title={`This isn't about ${e.name}`}
                  >
                    not about this
                  </button>
                </li>
              ))}
            </ul>
          )}
          {past.length > 0 && (
            <details className="mt-4">
              <summary className="cursor-pointer font-mono text-[11px] text-faint hover:text-foreground">
                {past.length} past {past.length === 1 ? "version" : "versions"}
              </summary>
              <ul className="mt-2 space-y-1.5">
                {past.map((f) => (
                  <li key={f.id} className="flex items-baseline gap-3 text-[13px] text-muted">
                    <span className="w-16 shrink-0 font-mono text-[11px] text-faint">{shortDate(parseUtc(f.learned)?.toISOString())}</span>
                    <span>{f.fact}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </Section>

        {(e.commitments.length > 0 || e.decisions.length > 0 || e.events.length > 0) && (
          <Section title="Comes up in">
            <div className="space-y-4 text-[14px]">
              {e.commitments.length > 0 && (
                <div>
                  <p className="font-mono text-[10px] uppercase tracking-widest text-faint">Open commitments</p>
                  <ul className="mt-1 space-y-0.5">
                    {e.commitments.map((c) => (
                      <li key={c.id}>
                        <Link href="/commitments" className="text-foreground underline-offset-4 hover:underline">
                          {c.description}
                        </Link>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {e.decisions.length > 0 && (
                <div>
                  <p className="font-mono text-[10px] uppercase tracking-widest text-faint">Decisions</p>
                  <ul className="mt-1 space-y-0.5">
                    {e.decisions.map((d) => (
                      <li key={d.id}>
                        <Link href="/decisions" className="text-foreground underline-offset-4 hover:underline">
                          {d.title}
                        </Link>
                        {d.status !== "open" && <span className="ml-2 font-mono text-[11px] text-faint">{d.status}</span>}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {e.events.length > 0 && (
                <div>
                  <p className="font-mono text-[10px] uppercase tracking-widest text-faint">Calendar</p>
                  <ul className="mt-1 space-y-0.5">
                    {e.events.map((ev, i) => {
                      const d = parseUtc(ev.starts_at);
                      return (
                        <li key={`${ev.key}-${i}`} className={ev.upcoming ? "text-foreground" : "text-muted"}>
                          <span className="mr-2 font-mono text-[11px] text-faint">
                            {d ? d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) : ""}
                          </span>
                          {ev.key ? (
                            <Link href={`/today?brief=${encodeURIComponent(ev.key)}`} className="underline-offset-4 hover:underline">
                              {ev.title}
                            </Link>
                          ) : (
                            ev.title
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </div>
              )}
            </div>
          </Section>
        )}

        {e.person && e.person.mentions.length > 0 && (
          <Section title="In your chats">
            <ul className="space-y-2">
              {e.person.mentions.map((m, i) => (
                <li key={i} className="text-[13px] text-muted">
                  <Link href={`/reflect?chat=${encodeURIComponent(m.session_id)}`} className="hover:text-foreground">
                    <span className="mr-2 font-mono text-[11px] text-faint">{shortDate(parseUtc(m.timestamp)?.toISOString())}</span>
                    {m.text}
                  </Link>
                </li>
              ))}
            </ul>
          </Section>
        )}

        <Section title="Edit">
          <div className="space-y-4 text-[14px]">
            {renaming ? (
              <form
                onSubmit={(ev) => {
                  ev.preventDefault();
                  if (!name.trim() || name.trim() === e.name) return setRenaming(false);
                  run(async () => {
                    setE({ ...e, ...(await updateEntity(e.id, { name: name.trim() })) });
                    setRenaming(false);
                  });
                }}
                className="flex gap-2"
              >
                <input
                  autoFocus
                  value={name}
                  onChange={(ev) => setName(ev.target.value)}
                  maxLength={80}
                  aria-label="Name"
                  className="w-full max-w-xs rounded-xl border border-border-soft bg-void px-3 py-2 text-[14px] text-foreground focus:outline-none focus:ring-1 focus:ring-foreground/30"
                />
                <button type="submit" disabled={busy} className="rounded-xl bg-foreground px-3 py-2 text-[13px] font-medium text-void disabled:opacity-30">
                  Save
                </button>
              </form>
            ) : (
              <div className="flex flex-wrap items-center gap-4">
                <button type="button" onClick={() => setRenaming(true)} className={action}>
                  rename
                </button>
                <label className="flex items-center gap-2 font-mono text-[11px] text-faint">
                  kind
                  <select
                    value={e.kind}
                    disabled={busy}
                    onChange={(ev) => run(async () => setE({ ...e, ...(await updateEntity(e.id, { kind: ev.target.value as EntityKind })) }))}
                    className="rounded-lg border border-border-soft bg-surface px-2 py-1 text-[12px] text-muted focus:outline-none"
                  >
                    {KINDS.map((k) => (
                      <option key={k} value={k}>
                        {KIND_LABEL[k]}
                      </option>
                    ))}
                  </select>
                </label>
                <button type="button" onClick={() => setMerging((v) => !v)} className={action}>
                  {merging ? "cancel merge" : "same as another..."}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={async () => {
                    const ok = await confirmAction({
                      title: `Remove ${e.name} from the graph?`,
                      body: "The memories that mention it are kept.",
                      confirmLabel: "Remove",
                      danger: true,
                    });
                    if (!ok) return;
                    run(async () => {
                      await deleteEntity(e.id);
                      router.replace("/memory/graph");
                    });
                  }}
                  className={`${action} ml-auto`}
                >
                  remove from graph
                </button>
              </div>
            )}
            {merging && (
              <div className="rounded-xl border border-border-soft bg-void p-4">
                <p className="text-[13px] text-muted">
                  Find the one that is really {e.name}. Its memories, connections and names move here.
                </p>
                <input
                  autoFocus
                  value={mergeQuery}
                  onChange={(ev) => setMergeQuery(ev.target.value)}
                  placeholder="Search by name"
                  aria-label="Search entities to merge"
                  className="mt-3 w-full max-w-xs rounded-xl border border-border-soft bg-surface px-3 py-2 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30"
                />
                <ul className="mt-2 space-y-1">
                  {(searching ? mergeHits : []).map((h) => (
                    <li key={h.id} className="flex items-center gap-3 text-[13px]">
                      <span className="text-foreground">{h.name}</span>
                      <span className="font-mono text-[11px] text-faint">
                        {KIND_LABEL[h.kind]} · {h.fact_count} {h.fact_count === 1 ? "memory" : "memories"}
                      </span>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          run(async () => {
                            await mergeEntity(e.id, h.id);
                            setMerging(false);
                            setMergeQuery("");
                            load();
                          }, `Merged ${h.name} into ${e.name}.`)
                        }
                        className={action}
                      >
                        merge into {e.name}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </Section>
      </div>
    </AppPage>
  );
}
