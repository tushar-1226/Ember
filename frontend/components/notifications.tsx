"use client";

/**
 * Ember's notifications inside the app: a bell with the unread count, a
 * panel listing recent ones, and a brief toast when a new one arrives while
 * the app is open on a device that doesn't get them pushed (pushed ones are
 * already shown by the system). The hook polls once a minute and whenever
 * the tab comes back into view; it also reports the browser's time zone, so
 * reminders and the morning summary run on the user's own clock.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { getNotifications, markNotificationsRead, type AppNotification } from "@/lib/api";
import { pushState, PUSH_CHANGED, syncTimeZone } from "@/lib/push";

const POLL_MS = 60_000;

export function useNotifications(account: string | null) {
  const [items, setItems] = useState<AppNotification[]>([]);
  const [unread, setUnread] = useState(0);
  const [toast, setToast] = useState<AppNotification | null>(null);
  const seen = useRef<Set<string> | null>(null);
  const pushedHere = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const data = await getNotifications(20);
      setItems(data.items);
      setUnread(data.unread);
      const ids = new Set(data.items.map((n) => n.id));
      if (seen.current) {
        const fresh = data.items.find((n) => !n.read && !seen.current!.has(n.id));
        if (fresh && !pushedHere.current && document.visibilityState === "visible") setToast(fresh);
      }
      seen.current = ids; // the first load sets the baseline: no toast for old ones
    } catch {
      /* offline or signed out: try again next time */
    }
  }, []);

  useEffect(() => {
    if (!account) return;
    syncTimeZone(account).catch(() => {});
    const checkPush = () =>
      pushState()
        .then((s) => (pushedHere.current = s === "on"))
        .catch(() => {});
    checkPush();
    const first = setTimeout(refresh, 0);
    const timer = setInterval(refresh, POLL_MS);
    const onVisible = () => document.visibilityState === "visible" && refresh();
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener(PUSH_CHANGED, checkPush);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener(PUSH_CHANGED, checkPush);
    };
  }, [account, refresh]);

  const markAllRead = useCallback(async () => {
    if (!unread) return;
    setUnread(0);
    try {
      await markNotificationsRead();
    } catch {
      refresh();
    }
  }, [unread, refresh]);

  const dismissToast = useCallback(() => setToast(null), []);

  return { items, unread, toast, dismissToast, markAllRead, refresh };
}

function timeAgo(iso: string | null, now = Date.now()): string {
  if (!iso) return "";
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 60) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} h ago`;
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

function BellIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" className={className} width="18" height="18" aria-hidden>
      <path
        d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15zM10 20a2 2 0 0 0 4 0"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function NotificationBell({
  items,
  unread,
  onOpen,
  onNavigate,
}: {
  items: AppNotification[];
  unread: number;
  /** The panel opened: what's in it counts as read. */
  onOpen: () => void;
  onNavigate?: () => void;
}) {
  const [open, setOpen] = useState(false);
  // What was unread when the panel opened keeps its dot until it closes.
  const [wasUnread, setWasUnread] = useState<Set<string>>(new Set());
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function toggle() {
    if (!open) {
      setWasUnread(new Set(items.filter((n) => !n.read).map((n) => n.id)));
      onOpen();
    }
    setOpen((v) => !v);
  }

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        aria-label={unread ? `Notifications, ${unread} unread` : "Notifications"}
        title="Notifications"
        className="relative grid h-8 w-8 place-items-center rounded-lg text-faint transition-colors hover:bg-raised/60 hover:text-foreground"
      >
        <BellIcon />
        {unread > 0 && (
          <span className="absolute -right-0.5 -top-0.5 grid h-4 min-w-4 place-items-center rounded-full bg-foreground px-1 font-mono text-[9px] font-semibold text-void">
            {unread > 9 ? "9+" : unread}
          </span>
        )}
      </button>

      {open && (
        <div className="absolute bottom-full left-0 z-50 mb-2 w-72 overflow-hidden rounded-xl border border-border bg-surface shadow-lg">
          <div className="flex items-center justify-between border-b border-border-soft px-4 py-2.5">
            <p className="font-mono text-[10px] uppercase tracking-widest text-faint">Notifications</p>
            <Link
              href="/settings#reminders"
              onClick={() => {
                setOpen(false);
                onNavigate?.();
              }}
              className="font-mono text-[10px] uppercase tracking-widest text-faint hover:text-foreground"
            >
              settings
            </Link>
          </div>
          {items.length === 0 ? (
            <p className="px-4 py-6 text-center text-[13px] text-muted">
              Nothing yet. Reminders and the morning summary show up here.
            </p>
          ) : (
            <ul className="max-h-80 overflow-y-auto">
              {items.map((n) => (
                <li key={n.id} className="border-b border-border-soft last:border-b-0">
                  <Link
                    href={n.url && n.url.startsWith("/") && !n.url.startsWith("//") ? n.url : "/commitments"}
                    onClick={() => {
                      setOpen(false);
                      onNavigate?.();
                    }}
                    className="flex gap-2.5 px-4 py-3 transition-colors hover:bg-raised/60"
                  >
                    <span
                      className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${wasUnread.has(n.id) ? "bg-accent" : "bg-transparent"}`}
                      aria-hidden
                    />
                    <span className="min-w-0 flex-1">
                      <span className="block text-[13px] font-medium text-foreground">{n.title}</span>
                      <span className="mt-0.5 block text-[13px] leading-snug text-muted">{n.body}</span>
                      <span className="mt-1 block font-mono text-[10px] text-faint">{timeAgo(n.created_at)}</span>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

export function NotificationToast({ note, onClose }: { note: AppNotification | null; onClose: () => void }) {
  useEffect(() => {
    if (!note) return;
    const t = setTimeout(onClose, 10_000);
    return () => clearTimeout(t);
  }, [note, onClose]);

  if (!note) return null;
  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed bottom-5 right-5 z-[60] flex w-80 gap-3 rounded-xl border border-border bg-surface px-4 py-3 shadow-lg"
    >
      <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-accent" aria-hidden />
      <Link
        href={note.url && note.url.startsWith("/") && !note.url.startsWith("//") ? note.url : "/commitments"}
        onClick={onClose}
        className="min-w-0 flex-1"
      >
        <p className="text-[13px] font-medium text-foreground">{note.title}</p>
        <p className="mt-0.5 text-[13px] leading-snug text-muted">{note.body}</p>
      </Link>
      <button
        type="button"
        onClick={onClose}
        aria-label="Dismiss"
        className="self-start font-mono text-[10px] uppercase tracking-widest text-faint hover:text-foreground"
      >
        close
      </button>
    </div>
  );
}
