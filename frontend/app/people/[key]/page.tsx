"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { AppPage } from "@/components/app-page";
import { createLoop, deleteMemoryFact, findEntity, forgetPerson, getPerson, renamePerson, type PersonDetail } from "@/lib/api";
import { duePresets, notifyLoopsChanged } from "@/lib/commitments";
import { shortDate } from "@/lib/memory-format";
import { birthdayLabel, sinceLabel } from "@/lib/people";
import { confirmAction } from "@/components/feedback";
import { humanize } from "@/lib/errors";

export default function PersonPage() {
  const params = useParams<{ key: string }>();
  const key = decodeURIComponent(params.key);
  const router = useRouter();
  const [person, setPerson] = useState<PersonDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [newName, setNewName] = useState("");
  const [busy, setBusy] = useState(false);
  const [entityId, setEntityId] = useState<string | null>(null);

  useEffect(() => {
    getPerson(key)
      .then(setPerson)
      .catch(() => setError("Ember doesn't know anyone by that name."));
    // Their page in the knowledge graph, with connections and past versions.
    findEntity(key)
      .then((r) => setEntityId(r.id))
      .catch(() => setEntityId(null));
  }, [key]);

  async function remindToReachOut() {
    if (!person) return;
    setBusy(true);
    try {
      // Tomorrow, so it shows up in the brief rather than nagging right now.
      await createLoop(`Reach out to ${person.name}`, duePresets()[1].date.toISOString());
      notifyLoopsChanged();
      setNotice(`Added "Reach out to ${person.name}" to your commitments for tomorrow.`);
    } catch (e) {
      setNotice(humanize(e, "Couldn't add that."));
    } finally {
      setBusy(false);
    }
  }

  async function rename(e: React.FormEvent) {
    e.preventDefault();
    const name = newName.trim();
    if (!person || !name || name === person.name) return setRenaming(false);
    setBusy(true);
    try {
      const r = await renamePerson(person.key, name);
      router.replace(`/people/${encodeURIComponent(r.key)}`);
    } catch {
      setNotice("Couldn't rename them.");
    } finally {
      setBusy(false);
    }
  }

  async function forget() {
    if (!person) return;
    const ok = await confirmAction({
      title: `Forget everything about ${person.name}?`,
      body: "Every memory Ember has about them goes. This can't be undone.",
      confirmLabel: "Forget",
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await forgetPerson(person.key);
      router.replace("/people");
    } catch {
      setNotice("Couldn't forget them.");
      setBusy(false);
    }
  }

  async function forgetFact(id: string) {
    try {
      await deleteMemoryFact(id);
      setPerson((p) => p && { ...p, facts: p.facts.filter((f) => f.id !== id), fact_count: p.fact_count - 1 });
    } catch {
      /* stays listed */
    }
  }

  const button =
    "rounded-full border border-border-soft px-3.5 py-1.5 text-[12px] text-muted transition-colors hover:border-border hover:text-foreground disabled:opacity-40";

  if (error) {
    return (
      <AppPage eyebrow="People" title="Not found">
        <p className="text-[14px] text-muted">{error}</p>
        <Link href="/people" className="mt-4 inline-block text-[14px] text-foreground underline-offset-4 hover:underline">
          Back to people
        </Link>
      </AppPage>
    );
  }

  if (!person) {
    return (
      <AppPage eyebrow="People" title="Loading">
        <div className="h-40 rounded-2xl border border-border-soft bg-surface" aria-busy="true" />
      </AppPage>
    );
  }

  const bday = birthdayLabel(person.birthday);

  return (
    <AppPage
      eyebrow={person.relation ? `People · ${person.relation}` : "People"}
      title={person.name}
      actions={
        <div className="flex items-center gap-4">
          {entityId && (
            <Link
              href={`/entity/${encodeURIComponent(entityId)}`}
              className="font-mono text-[11px] text-faint underline-offset-4 hover:text-foreground hover:underline"
            >
              connections
            </Link>
          )}
          <Link href="/people" className="font-mono text-[11px] text-faint underline-offset-4 hover:text-foreground hover:underline">
            all people
          </Link>
        </div>
      }
    >
      <p className="font-mono text-[12px] text-muted">
        {sinceLabel(person.days_since_mentioned)}
        {bday && ` · ${bday}`}
        {` · ${person.fact_count} ${person.fact_count === 1 ? "memory" : "memories"}`}
      </p>

      {person.drifting && (
        <p className="mt-4 flex items-center gap-2 rounded-xl border border-border bg-surface px-4 py-3 text-[14px] text-foreground">
          <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" aria-hidden />
          You haven&apos;t mentioned {person.name} in a while. Worth checking in?
        </p>
      )}

      <div className="mt-5 flex flex-wrap gap-2">
        <Link
          href={`/reflect?new=1&ask=${encodeURIComponent(`What do you know about ${person.name}?`)}`}
          className="rounded-full bg-foreground px-3.5 py-1.5 text-[12px] font-medium text-void"
        >
          Ask Ember about {person.name}
        </Link>
        <button type="button" disabled={busy} onClick={remindToReachOut} className={button}>
          Remind me to reach out
        </button>
        <button
          type="button"
          onClick={() => {
            setNewName(person.name);
            setRenaming((v) => !v);
          }}
          className={button}
        >
          Rename or merge
        </button>
        <button type="button" disabled={busy} onClick={forget} className={button}>
          Forget {person.name}
        </button>
      </div>

      {renaming && (
        <form onSubmit={rename} className="mt-4 flex max-w-md gap-2">
          <input
            autoFocus
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            aria-label="New name"
            className="w-full rounded-xl border border-border-soft bg-void px-4 py-2 text-[14px] text-foreground focus:outline-none focus:ring-1 focus:ring-foreground/30"
          />
          <button type="submit" disabled={busy} className="shrink-0 rounded-xl bg-foreground px-4 py-2 text-[13px] font-medium text-void disabled:opacity-40">
            Save
          </button>
        </form>
      )}
      {renaming && (
        <p className="mt-2 text-[12px] text-faint">Use the name of someone already here to merge the two, e.g. &ldquo;Mom&rdquo; into &ldquo;Mother&rdquo;.</p>
      )}
      {notice && <p role="status" className="mt-4 text-[13px] text-muted">{notice}</p>}

      <div className="mt-8 grid items-start gap-5 lg:grid-cols-[1fr_320px]">
        <section className="rounded-2xl border border-border-soft bg-surface p-5">
          <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">What Ember knows</h2>
          <ul className="mt-3 space-y-2">
            {person.facts.map((f) => (
              <li key={f.id} className="flex items-start gap-3 rounded-xl border border-border-soft px-4 py-2.5">
                <div className="min-w-0 flex-1">
                  <p className="text-[14px] text-foreground">{f.fact}</p>
                  <p className="mt-0.5 font-mono text-[11px] text-faint">
                    {shortDate(f.learned)}
                    {f.session_id && (
                      <>
                        {" · "}
                        <Link href={`/reflect?chat=${encodeURIComponent(f.session_id)}`} className="underline-offset-4 hover:text-muted hover:underline">
                          source chat
                        </Link>
                      </>
                    )}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => forgetFact(f.id)}
                  className="shrink-0 font-mono text-[10px] uppercase tracking-widest text-faint hover:text-foreground"
                >
                  forget
                </button>
              </li>
            ))}
          </ul>
        </section>

        <div className="space-y-5">
          <section className="rounded-2xl border border-border-soft bg-surface p-5">
            <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">Open promises</h2>
            {person.open_commitments.length === 0 ? (
              <p className="mt-3 text-[14px] text-muted">None.</p>
            ) : (
              <ul className="mt-3 space-y-1.5">
                {person.open_commitments.map((c) => (
                  <li key={c.id} className="text-[14px] text-foreground">
                    {c.description}
                  </li>
                ))}
              </ul>
            )}
            <Link href="/commitments" className="mt-3 inline-block font-mono text-[11px] text-faint underline-offset-4 hover:text-foreground hover:underline">
              all commitments
            </Link>
          </section>

          <section className="rounded-2xl border border-border-soft bg-surface p-5">
            <h2 className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">Recently in your chats</h2>
            {person.mentions.length === 0 ? (
              <p className="mt-3 text-[14px] text-muted">Not mentioned in a chat yet.</p>
            ) : (
              <ul className="mt-3 space-y-3">
                {person.mentions.map((m, i) => (
                  <li key={i}>
                    <Link href={`/reflect?chat=${encodeURIComponent(m.session_id)}`} className="block text-[13px] text-muted hover:text-foreground">
                      {m.text}
                    </Link>
                    <p className="mt-0.5 font-mono text-[10px] text-faint">{shortDate(m.timestamp)}</p>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </div>
    </AppPage>
  );
}
