"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { motion, AnimatePresence } from "framer-motion";
import { usePathname, useRouter } from "next/navigation";
import { useSession, signOut } from "next-auth/react";
import { getChats, getLoops, type ChatSummary } from "@/lib/api";
import { dueGroup, LOOPS_CHANGED } from "@/lib/commitments";
import { NotificationBell, NotificationToast, useNotifications } from "@/components/notifications";
import { CommandPalette, openCommandPalette } from "@/components/command-palette";

/* --- Inline icons (no external icon lib) ------------------------------------ */
type IconProps = { className?: string };
const I = {
  new: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  today: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <circle cx="12" cy="12" r="4" stroke="currentColor" strokeWidth="1.8" />
      <path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  ),
  commitments: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M9 11l3 3 8-8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  ),
  people: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <circle cx="9" cy="8" r="3.5" stroke="currentColor" strokeWidth="1.8" />
      <path d="M2.5 20a6.5 6.5 0 0 1 13 0M16 4.5a3.5 3.5 0 0 1 0 7M18 14a6.5 6.5 0 0 1 3.5 6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  ),
  privacy: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
    </svg>
  ),
  review: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <rect x="3.5" y="5" width="17" height="15" rx="2" stroke="currentColor" strokeWidth="1.8" />
      <path d="M3.5 10h17M8 3v4M16 3v4M8.5 14.5l2 2 4-4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  decisions: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M6 3v18M6 4h11l-2.5 4L17 12H6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  wellbeing: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M3 12h4l2-5 4 10 2-5h6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  chats: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M21 15a2 2 0 0 1-2 2H8l-4 4V5a2 2 0 0 1 2-2h13a2 2 0 0 1 2 2z" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
    </svg>
  ),
  memory: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.8" />
      <circle cx="12" cy="12" r="8.5" stroke="currentColor" strokeWidth="1.8" strokeDasharray="3 3" />
    </svg>
  ),
  projects: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
    </svg>
  ),
  integrations: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M9 7V3M15 7V3M7 7h10v4a5 5 0 0 1-10 0zM12 16v5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  customize: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  ),
  code: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="18" height="18">
      <path d="M16 18l6-6-6-6M8 6l-6 6 6 6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  search: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="16" height="16">
      <circle cx="11" cy="11" r="7" stroke="currentColor" strokeWidth="1.8" />
      <path d="M20 20l-3.5-3.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  ),
  menu: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="20" height="20">
      <path d="M4 6h16M4 12h16M4 18h16" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  trash: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="14" height="14">
      <path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m2 0v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  signOut: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" className={p.className} width="16" height="16">
      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
};

type NavItem = { key: string; label: string; Icon: (p: IconProps) => React.ReactElement; href: string; match: string };

const NAV_GROUPS: { label: string | null; items: NavItem[] }[] = [
  {
    label: null,
    items: [
      { key: "today", label: "Today", Icon: I.today, href: "/today", match: "/today" },
      { key: "chats", label: "Chats", Icon: I.chats, href: "/reflect", match: "/reflect" },
      { key: "commitments", label: "Commitments", Icon: I.commitments, href: "/commitments", match: "/commitments" },
      { key: "review", label: "Weekly review", Icon: I.review, href: "/review", match: "/review" },
    ],
  },
  {
    label: "You",
    items: [
      { key: "people", label: "People", Icon: I.people, href: "/people", match: "/people" },
      { key: "memory", label: "Memory", Icon: I.memory, href: "/memory", match: "/memory" },
      { key: "decisions", label: "Decisions", Icon: I.decisions, href: "/decisions", match: "/decisions" },
      { key: "wellbeing", label: "Wellbeing", Icon: I.wellbeing, href: "/wellbeing", match: "/wellbeing" },
      { key: "privacy", label: "Privacy", Icon: I.privacy, href: "/privacy", match: "/privacy" },
    ],
  },
  {
    label: "Build",
    items: [
      { key: "projects", label: "Projects", Icon: I.projects, href: "/projects", match: "/projects" },
      { key: "code", label: "Ember Code", Icon: I.code, href: "/code", match: "/code" },
      { key: "integrations", label: "Integrations", Icon: I.integrations, href: "/flower/dashboard", match: "/flower" },
    ],
  },
];

/**
 * The app's left rail, shared by every signed-in surface.
 *
 * Only the chat page drives conversations itself, so the chat handlers are
 * optional: anywhere else, picking a chat or starting a new one navigates to
 * the chat page, and the rail loads its own recents when none are passed in.
 */
export function Sidebar({
  chats: chatsProp,
  activeId = "",
  onNewChat,
  onSelectChat,
  onDeleteChat,
  onOpenCustomize,
}: {
  chats?: ChatSummary[];
  activeId?: string;
  onNewChat?: () => void;
  onSelectChat?: (id: string) => void;
  onDeleteChat?: (id: string) => void;
  onOpenCustomize?: () => void;
}) {
  const pathname = usePathname() || "";
  const router = useRouter();
  const [open, setOpen] = useState(false); // mobile drawer
  const [ownChats, setOwnChats] = useState<ChatSummary[]>([]);
  const { data: session, status } = useSession();

  useEffect(() => {
    if (chatsProp || status !== "authenticated") return;
    getChats().then(setOwnChats).catch(() => setOwnChats([]));
  }, [chatsProp, status]);

  // Overdue plus due today, shown next to Commitments; any page that changes
  // a commitment announces it, so the count stays current.
  const [dueCount, setDueCount] = useState(0);
  useEffect(() => {
    if (status !== "authenticated") return;
    const refresh = () =>
      getLoops("open")
        .then((list) => {
          const now = new Date();
          setDueCount(list.filter((l) => ["overdue", "today"].includes(dueGroup(l, now))).length);
        })
        .catch(() => {});
    refresh();
    window.addEventListener(LOOPS_CHANGED, refresh);
    return () => window.removeEventListener(LOOPS_CHANGED, refresh);
  }, [status]);

  const notes = useNotifications(status === "authenticated" ? session?.user?.email || "account" : null);

  const chats = chatsProp ?? ownChats;
  const newChat = onNewChat ?? (() => router.push("/reflect?new=1"));
  const selectChat = onSelectChat ?? ((id: string) => router.push(`/reflect?chat=${encodeURIComponent(id)}`));

  const email = session?.user?.email || "";
  const user = {
    firstName: email ? email[0].toUpperCase() : "U",
    fullName: session?.user?.name || email || "Account",
    imageUrl: session?.user?.image || "",
  };

  const navLink =
    "flex w-full items-center gap-3 rounded-lg px-3 py-1.5 text-[14px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-foreground/40";

  const content = (
    <div className="flex h-full w-64 flex-col border-r border-border-soft bg-surface">
      {/* Wordmark */}
      <div className="flex items-center gap-2 px-4 pb-2 pt-5">
        <span className="relative grid h-6 w-6 place-items-center">
          <span className="absolute h-2 w-2 rounded-full bg-accent" />
          <span className="absolute h-6 w-6 rounded-full border border-accent/25" />
        </span>
        <span className="font-display text-lg font-semibold tracking-tight text-foreground">Ember</span>
      </div>

      {/* New chat + search */}
      <div className="space-y-1.5 px-3 pt-3">
        <button
          onClick={() => {
            newChat();
            setOpen(false);
          }}
          className="flex w-full items-center gap-2.5 rounded-xl border border-border-soft bg-raised/60 px-3 py-2.5 text-sm font-medium text-foreground transition-colors hover:border-border hover:bg-raised"
        >
          <I.new className="text-muted" />
          New chat
        </button>
        <button
          onClick={() => {
            setOpen(false);
            openCommandPalette();
          }}
          className="flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-[13px] text-muted transition-colors hover:bg-raised/60 hover:text-foreground"
          title="Search chats, memories and pages"
        >
          <I.search className="text-faint" />
          <span className="flex-1 text-left">Search</span>
          <kbd className="rounded border border-border-soft px-1.5 py-0.5 font-mono text-[10px] text-faint">Ctrl K</kbd>
        </button>
      </div>

      {/* Primary nav */}
      <nav className="mt-3 space-y-0.5 px-3" aria-label="Main">
        {NAV_GROUPS.map((group) => (
          <div key={group.label ?? "main"} className={group.label ? "pt-3" : ""}>
            {group.label && (
              <p className="px-3 pb-1 font-mono text-[10px] uppercase tracking-[0.2em] text-faint">{group.label}</p>
            )}
            <div className="space-y-0.5">
              {group.items.map(({ key, label, Icon, href, match }) => {
                const isActive = pathname === match || pathname.startsWith(`${match}/`);
                return (
                  <Link
                    key={key}
                    href={href}
                    onClick={() => setOpen(false)}
                    aria-current={isActive ? "page" : undefined}
                    className={`${navLink} ${
                      isActive ? "bg-foreground text-void" : "text-muted hover:bg-raised/60 hover:text-foreground"
                    }`}
                  >
                    <Icon className={isActive ? "text-void" : "text-faint"} />
                    <span className="flex-1">{label}</span>
                    {key === "commitments" && dueCount > 0 && (
                      <span
                        className={`rounded-full px-1.5 font-mono text-[10px] ${isActive ? "bg-void/15 text-void" : "bg-raised text-foreground"}`}
                        aria-label={`${dueCount} due`}
                      >
                        {dueCount}
                      </span>
                    )}
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
        {onOpenCustomize && (
          <button
            onClick={() => {
              onOpenCustomize();
              setOpen(false);
            }}
            className={`${navLink} text-muted hover:bg-raised/60 hover:text-foreground`}
          >
            <I.customize className="text-faint" />
            Customize
          </button>
        )}
      </nav>

      {/* Recents */}
      <div className="mt-4 min-h-0 flex-1 overflow-y-auto px-3 pb-3" data-lenis-prevent>
        <p className="px-3 pb-1.5 font-mono text-[10px] uppercase tracking-[0.2em] text-faint">Recents</p>
        {chats.length === 0 ? (
          <p className="px-3 py-2 text-[13px] text-faint">No conversations yet.</p>
        ) : (
          <div className="space-y-0.5">
            {chats.map((c) => {
              const active = c.id === activeId;
              return (
                <div
                  key={c.id}
                  className={`group flex items-center gap-1 rounded-lg pr-1 transition-colors ${
                    active ? "bg-raised" : "hover:bg-raised/60"
                  }`}
                >
                  <button
                    onClick={() => {
                      selectChat(c.id);
                      setOpen(false);
                    }}
                    className={`min-w-0 flex-1 truncate px-3 py-2 text-left text-[13px] ${
                      active ? "text-foreground" : "text-muted group-hover:text-foreground"
                    }`}
                    title={c.title}
                  >
                    {c.title || "Untitled"}
                  </button>
                  {onDeleteChat && (
                    <button
                      onClick={() => onDeleteChat(c.id)}
                      className="shrink-0 rounded-md p-1.5 text-faint opacity-0 transition hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100"
                      title="Delete chat"
                      aria-label={`Delete chat ${c.title || "Untitled"}`}
                    >
                      <I.trash />
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* User footer — opens Settings */}
      <div className="flex items-center justify-between border-t border-border-soft px-3 py-3">
        <Link
          href="/settings"
          onClick={() => setOpen(false)}
          className="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg px-1.5 py-1.5 transition-colors hover:bg-raised/60"
          title="Settings"
        >
          <span className="grid h-7 w-7 shrink-0 place-items-center overflow-hidden rounded-full bg-raised text-xs font-semibold text-foreground">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            {user.imageUrl ? <img src={user.imageUrl} alt="" className="h-full w-full object-cover" /> : user.firstName}
          </span>
          <div className="min-w-0 flex-1">
            <p className="truncate text-[13px] font-medium text-foreground">{user.fullName}</p>
            <p className="text-[11px] text-faint">Settings</p>
          </div>
        </Link>
        <div className="flex items-center gap-0.5 pl-2">
          <NotificationBell
            items={notes.items}
            unread={notes.unread}
            onOpen={notes.markAllRead}
            onNavigate={() => setOpen(false)}
          />
          <button
            onClick={() => signOut({ callbackUrl: "/login" })}
            className="grid h-8 w-8 place-items-center rounded-lg text-faint transition-colors hover:bg-raised/60 hover:text-foreground"
            aria-label="Sign out"
            title="Sign out"
          >
            <I.signOut />
          </button>
        </div>
      </div>
    </div>
  );

  return (
    <>
      <CommandPalette chats={chats} onSelectChat={selectChat} onNewChat={newChat} />
      <NotificationToast note={notes.toast} onClose={notes.dismissToast} />

      {/* Mobile open button */}
      <button
        onClick={() => setOpen(true)}
        className="fixed left-4 top-4 z-40 grid h-10 w-10 place-items-center rounded-xl border border-border-soft bg-surface text-muted md:hidden"
        aria-label="Open menu"
      >
        <I.menu />
      </button>

      {/* Desktop: fixed sidebar */}
      <aside className="fixed inset-y-0 left-0 z-30 hidden md:block">{content}</aside>

      {/* Mobile: slide-over drawer */}
      <AnimatePresence>
        {open && (
          <>
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.15 }}
              onClick={() => setOpen(false)}
              className="fixed inset-0 z-40 bg-black/60 md:hidden"
            />
            <motion.aside
              initial={{ x: "-100%" }}
              animate={{ x: 0 }}
              exit={{ x: "-100%" }}
              transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
              className="fixed inset-y-0 left-0 z-50 md:hidden"
            >
              {content}
            </motion.aside>
          </>
        )}
      </AnimatePresence>
    </>
  );
}
