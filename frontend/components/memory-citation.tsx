"use client";

/**
 * Provenance chips — the "why do you know this?" affordance under an assistant
 * reply. The backend already records which memories were retrieved for each
 * message (chat_messages.used_memory_ids); this surfaces them, and lets the
 * user click through to the conversation a memory was actually learned in.
 *
 * Monochrome by design: these are inert records, not live indicators, so no
 * accent colour and no motion.
 */

import { useEffect, useState } from "react";
import { getMemorySource, learnedViaApp, type MemorySource, type UsedMemory } from "@/lib/api";

function formatDate(ts: string | null): string {
  if (!ts) return "undated";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "undated";
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    ...(sameYear ? {} : { year: "numeric" }),
  });
}

function SourcePanel({ memoryId }: { memoryId: string }) {
  const [source, setSource] = useState<MemorySource | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  // The panel is mounted fresh each time a chip is expanded, so initial state
  // is already correct — no need to reset it here.
  useEffect(() => {
    let cancelled = false;
    getMemorySource(memoryId)
      .then((s) => {
        if (!cancelled) setSource(s);
      })
      .catch((err) => {
        if (cancelled) return;
        // Replies generated before provenance ids were corrected point at rows
        // that no longer resolve — say so plainly instead of failing silently.
        setError(
          String(err).includes("404")
            ? "This memory is no longer stored, so its source can't be shown."
            : "Couldn't load the source for this memory."
        );
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [memoryId]);

  if (loading) {
    return <p className="px-3 py-2 font-mono text-[11px] text-faint">Loading source…</p>;
  }
  if (error) {
    return <p className="px-3 py-2 font-mono text-[11px] text-faint">{error}</p>;
  }
  if (!source) return null;

  if (source.messages.length === 0) {
    const app = learnedViaApp(source.learned_via);
    return (
      <p className="px-3 py-2 font-mono text-[11px] text-faint">
        {app
          ? `Added by ${app} through MCP on ${formatDate(source.timestamp)}.`
          : `Learned ${formatDate(source.timestamp)} — the original conversation is no longer available.`}
      </p>
    );
  }

  return (
    <div className="space-y-2 px-3 py-2">
      <p className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint">
        {source.session_title || "Conversation"} · {formatDate(source.timestamp)}
      </p>
      {source.messages.map((m) => (
        <div
          key={m.id}
          className={`rounded-lg border px-3 py-2 text-[13px] leading-relaxed ${
            m.is_anchor
              ? "border-border-soft bg-surface/80 text-foreground"
              : "border-transparent bg-surface/40 text-muted"
          }`}
        >
          <span className="mr-2 font-mono text-[10px] uppercase tracking-[0.2em] text-faint">
            {m.role === "user" ? "You" : "Ember"}
          </span>
          {m.content}
          {m.truncated && <span className="text-faint"> …</span>}
        </div>
      ))}
    </div>
  );
}

export function MemoryCitation({ memories }: { memories: UsedMemory[] }) {
  const [open, setOpen] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  if (!memories || memories.length === 0) return null;

  return (
    <div className="mt-3 border-t border-border-soft pt-2">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint transition-colors hover:text-muted"
      >
        {open ? "Hide" : "Drew on"} {memories.length}{" "}
        {memories.length === 1 ? "memory" : "memories"}
      </button>

      {open && (
        <ul className="mt-2 space-y-1.5">
          {memories.map((m) => (
            <li key={m.id} className="rounded-xl border border-border-soft bg-surface/40">
              <button
                type="button"
                onClick={() => setExpandedId((cur) => (cur === m.id ? null : m.id))}
                className="flex w-full items-start gap-2 px-3 py-2 text-left"
              >
                <span className="mt-[3px] font-mono text-[10px] uppercase tracking-[0.2em] text-faint">
                  {m.memory_type === "procedural" ? "Wf" : "Fact"}
                </span>
                <span className="flex-1 text-[13px] leading-snug text-muted">{m.content}</span>
                <span className="mt-[3px] shrink-0 font-mono text-[10px] text-faint">
                  {formatDate(m.timestamp)}
                </span>
              </button>
              {expandedId === m.id && (
                <div className="border-t border-border-soft">
                  <SourcePanel memoryId={m.id} />
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
