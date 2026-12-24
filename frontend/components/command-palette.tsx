"use client";

/**
 * Ctrl/Cmd+K: jump to any page, chat or memory from anywhere in the app.
 *
 * Mounted by the Sidebar, so it exists only on signed-in surfaces: it fetches
 * memories, and an unauthenticated fetch would sign the visitor out. Memories
 * are loaded once, the first time the palette opens, and filtered locally.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { getSemanticMemories, type ChatSummary, type SemanticMemory } from "@/lib/api";

const OPEN_EVENT = "ember:command-palette";

/** Open the palette from anywhere, e.g. a "Search" button. */
export function openCommandPalette() {
  window.dispatchEvent(new Event(OPEN_EVENT));
}

type Item = { id: string; group: string; label: string; hint?: string; run: () => void };

const PAGES: { label: string; href: string; hint?: string }[] = [
  { label: "Today", href: "/today", hint: "daily brief" },
  { label: "Commitments", href: "/commitments" },
  { label: "Weekly review", href: "/review", hint: "close out the week" },
  { label: "Chats", href: "/reflect" },
  { label: "People", href: "/people" },
  { label: "Decisions", href: "/decisions", hint: "decision journal" },
  { label: "Wellbeing", href: "/wellbeing", hint: "daily check-in" },
  { label: "Privacy", href: "/privacy", hint: "what Ember keeps" },
  { label: "Temporary chat", href: "/reflect?temp=1", hint: "nothing is saved" },
  { label: "Memory: facts", href: "/memory" },
  { label: "Memory: changes", href: "/memory/changes", hint: "how beliefs changed" },
  { label: "Memory: time travel", href: "/memory/time-travel" },
  { label: "Memory: fading", href: "/memory/fading" },
  { label: "Memory: graph", href: "/memory/graph" },
  { label: "Memory: lab", href: "/memory/lab", hint: "compare rankings" },
  { label: "Projects", href: "/projects" },
  { label: "Integrations", href: "/flower/dashboard" },
  { label: "Ember Code", href: "/code" },
  { label: "Settings", href: "/settings" },
];

function matches(text: string, q: string) {
  return text.toLowerCase().includes(q);
}

export function CommandPalette({
  chats,
  onSelectChat,
  onNewChat,
}: {
  chats: ChatSummary[];
  onSelectChat: (id: string) => void;
  onNewChat: () => void;
}) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [memories, setMemories] = useState<SemanticMemory[] | null>(null);
  const listRef = useRef<HTMLUListElement>(null);

  // Every open starts from an empty search with the first result selected.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setQuery("");
        setActive(0);
        setOpen((v) => !v);
      }
    }
    const onOpen = () => {
      setQuery("");
      setActive(0);
      setOpen(true);
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener(OPEN_EVENT, onOpen);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener(OPEN_EVENT, onOpen);
    };
  }, []);

  // Memories load once, the first time the palette opens.
  useEffect(() => {
    if (!open || memories !== null) return;
    getSemanticMemories()
      .then(setMemories)
      .catch(() => setMemories([]));
  }, [open, memories]);

  const items = useMemo<Item[]>(() => {
    const q = query.trim().toLowerCase();
    const close = () => setOpen(false);
    const out: Item[] = [];

    out.push({
      id: "action:new",
      group: "Actions",
      label: "New chat",
      run: () => {
        close();
        onNewChat();
      },
    });
    if (q) {
      out.push({
        id: "action:ask",
        group: "Actions",
        label: `Ask Ember: "${query.trim()}"`,
        run: () => {
          close();
          router.push(`/reflect?new=1&ask=${encodeURIComponent(query.trim())}`);
        },
      });
    }

    for (const p of PAGES) {
      if (!q || matches(p.label, q)) {
        out.push({
          id: `page:${p.href}`,
          group: "Go to",
          label: p.label,
          hint: p.hint,
          run: () => {
            close();
            router.push(p.href);
          },
        });
      }
    }

    const chatHits = (q ? chats.filter((c) => matches(c.title || "", q)) : chats).slice(0, q ? 8 : 5);
    for (const c of chatHits) {
      out.push({
        id: `chat:${c.id}`,
        group: "Chats",
        label: c.title || "Untitled",
        run: () => {
          close();
          onSelectChat(c.id);
        },
      });
    }

    if (q && memories) {
      for (const m of memories.filter((m) => matches(m.fact, q)).slice(0, 8)) {
        out.push({
          id: `memory:${m.id}`,
          group: "Memories",
          label: m.fact,
          hint: m.category || undefined,
          run: () => {
            close();
            router.push(`/memory?q=${encodeURIComponent(query.trim())}`);
          },
        });
      }
    }
    return out;
  }, [query, chats, memories, router, onNewChat, onSelectChat]);

  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  if (!open) return null;

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Escape") {
      setOpen(false);
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((i) => Math.min(i + 1, items.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      items[active]?.run();
    }
  }

  let lastGroup = "";
  return (
    <div
      className="fixed inset-0 z-[60] flex items-start justify-center bg-black/60 px-4 pt-[12vh]"
      onMouseDown={() => setOpen(false)}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Search"
        className="w-full max-w-xl overflow-hidden rounded-2xl border border-border bg-overlay"
        onMouseDown={(e) => e.stopPropagation()}
        onKeyDown={onKeyDown}
      >
        <div className="flex items-center gap-3 border-b border-border-soft px-4">
          <svg viewBox="0 0 24 24" fill="none" width="16" height="16" className="shrink-0 text-faint" aria-hidden>
            <circle cx="11" cy="11" r="7" stroke="currentColor" strokeWidth="1.8" />
            <path d="M20 20l-3.5-3.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
          </svg>
          <input
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            autoFocus
            placeholder="Search chats, memories and pages"
            aria-label="Search"
            aria-activedescendant={items[active] ? `cmd-${active}` : undefined}
            className="w-full bg-transparent py-3.5 text-[15px] text-foreground placeholder:text-faint focus:outline-none"
          />
          <kbd className="shrink-0 rounded border border-border-soft px-1.5 py-0.5 font-mono text-[10px] text-faint">Esc</kbd>
        </div>

        <ul ref={listRef} role="listbox" className="max-h-[55vh] overflow-y-auto p-1.5" data-lenis-prevent>
          {items.length === 0 && <li className="px-3 py-6 text-center text-[13px] text-faint">Nothing found.</li>}
          {items.map((it, i) => {
            const header = it.group !== lastGroup ? it.group : null;
            lastGroup = it.group;
            return (
              <li key={it.id} role="presentation">
                {header && (
                  <p className="px-3 pb-1 pt-2.5 font-mono text-[10px] uppercase tracking-[0.2em] text-faint">{header}</p>
                )}
                <button
                  id={`cmd-${i}`}
                  data-index={i}
                  role="option"
                  aria-selected={i === active}
                  onMouseMove={() => setActive(i)}
                  onClick={it.run}
                  className={`flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left text-[14px] ${
                    i === active ? "bg-raised text-foreground" : "text-muted"
                  }`}
                >
                  <span className="min-w-0 flex-1 truncate">{it.label}</span>
                  {it.hint && <span className="shrink-0 font-mono text-[11px] text-faint">{it.hint}</span>}
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}
