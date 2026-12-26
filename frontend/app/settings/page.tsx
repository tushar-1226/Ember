"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { signOut, useSession } from "next-auth/react";
import {
  getModels,
  getTokenStats,
  getUserProfile,
  getMyProfile,
  updateMyProfile,
  deleteAccount,
  clearAllMemory,
  exportUserData,
  importUserData,
  getApiKeys,
  revokeApiKey,
  createMcpKey,
  getReminderSettings,
  updateReminderSettings,
  removePushDevice,
  sendTestNotification,
  getCalendar,
  addCalendarFeed,
  syncCalendarFeed,
  removeCalendarFeed,
  createCalendarExport,
  disableCalendarExport,
  getWhatsApp,
  createWhatsAppLinkCode,
  updateWhatsApp,
  unlinkWhatsApp,
  type WhatsAppStatus,
  type WhatsAppLinkCode,
  type ApiKeyRecord,
  type NewMcpKey,
  type CalendarFeedInfo,
  type ReminderSettings,
  type ModelInfo,
  type TokenStat,
  type UserProfile,
} from "@/lib/api";
import {
  DEFAULT_PREFERENCES,
  DEFAULT_PROFILE,
  loadPreferences,
  loadProfile,
  savePreferences,
  saveProfile,
  type Preferences,
  type ProfileForm,
} from "@/lib/preferences";
import { browserTimeZone, disablePush, enablePush, notifyPushChanged, pushState, type PushState } from "@/lib/push";
import { confirmAction, toast, toastError } from "@/components/feedback";
import { humanize } from "@/lib/errors";

/** Compact human token count: 1234 -> "1.2K", 1_830_000 -> "1.83M". */
function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2).replace(/\.?0+$/, "")}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 100_000 ? 0 : 1).replace(/\.0$/, "")}K`;
  return String(Math.round(n));
}

/* --------------------------------------------------------------------------
 * Ember — Settings
 * A Claude-style two-pane settings surface in Ember's monochrome system.
 * Left: searchable section nav. Right: the active section.
 * Fully responsive — split panes on desktop, drill-down on mobile.
 *
 * Data here is scaffolding (placeholders / mock) — wire each section to the
 * backend as those features land.
 * ------------------------------------------------------------------------ */

type IconProps = { className?: string };
const Icon = {
  general: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <line x1="21" x2="14" y1="4" y2="4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <line x1="10" x2="3" y1="4" y2="4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <line x1="21" x2="12" y1="12" y2="12" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <line x1="8" x2="3" y1="12" y2="12" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <line x1="21" x2="16" y1="20" y2="20" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <line x1="12" x2="3" y1="20" y2="20" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <line x1="14" x2="14" y1="2" y2="6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <line x1="8" x2="8" y1="10" y2="14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <line x1="16" x2="16" y1="18" y2="22" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  whatsapp: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <path d="M5 18.5V6.5A2.5 2.5 0 0 1 7.5 4h9A2.5 2.5 0 0 1 19 6.5v7a2.5 2.5 0 0 1-2.5 2.5H9z" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" />
      <path d="M9 9h6M9 12h4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  reminders: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <path d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15zM10 20a2 2 0 0 0 4 0" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  calendar: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <rect x="3.5" y="5" width="17" height="15" rx="2" stroke="currentColor" strokeWidth="2" />
      <path d="M3.5 10h17M8 3v4M16 3v4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  account: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <circle cx="12" cy="8" r="4" stroke="currentColor" strokeWidth="2" />
      <path d="M4 20a8 8 0 0 1 16 0" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  privacy: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <path d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" />
    </svg>
  ),
  billing: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <rect x="3" y="5" width="18" height="14" rx="2" stroke="currentColor" strokeWidth="2" />
      <path d="M3 10h18" stroke="currentColor" strokeWidth="2" />
    </svg>
  ),
  usage: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <path d="M4 20V10M10 20V4M16 20v-6M22 20H2" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  capabilities: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <rect x="4" y="4" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="2" />
      <rect x="13" y="4" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="2" />
      <rect x="4" y="13" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="2" />
      <rect x="13" y="13" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="2" />
    </svg>
  ),
  connectors: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <path d="M9 7V4M15 7V4M7 7h10v4a5 5 0 0 1-10 0zM12 16v4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  close: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <path d="M6 6l12 12M18 6L6 18" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" />
    </svg>
  ),
  back: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="22" height="22" className={p.className}>
      <path d="M15 18l-6-6 6-6" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  ),
  search: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="20" height="20" className={p.className}>
      <circle cx="11" cy="11" r="7" stroke="currentColor" strokeWidth="2" />
      <path d="M20 20l-3-3" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  monitor: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="20" height="20" className={p.className}>
      <rect x="3" y="4" width="18" height="12" rx="1.5" stroke="currentColor" strokeWidth="2" />
      <path d="M9 20h6M12 16v4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  sun: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="20" height="20" className={p.className}>
      <circle cx="12" cy="12" r="4" stroke="currentColor" strokeWidth="2" />
      <path d="M12 2v2M12 20v2M4 12H2M22 12h-2M5 5l1.5 1.5M17.5 17.5L19 19M19 5l-1.5 1.5M6.5 17.5L5 19" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  ),
  moon: (p: IconProps) => (
    <svg viewBox="0 0 24 24" fill="none" width="20" height="20" className={p.className}>
      <path d="M20 14a8 8 0 1 1-10-10 6.5 6.5 0 0 0 10 10z" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" />
    </svg>
  ),
};

type SectionKey =
  | "general"
  | "reminders"
  | "whatsapp"
  | "calendar"
  | "account"
  | "privacy"
  | "billing"
  | "usage"
  | "capabilities"
  | "connectors";

const NAV: { key: SectionKey; label: string; Icon: (p: IconProps) => ReactNode }[] = [
  { key: "general", label: "General", Icon: Icon.general },
  { key: "reminders", label: "Reminders", Icon: Icon.reminders },
  { key: "whatsapp", label: "WhatsApp", Icon: Icon.whatsapp },
  { key: "calendar", label: "Calendar", Icon: Icon.calendar },
  { key: "account", label: "Account", Icon: Icon.account },
  { key: "privacy", label: "Privacy", Icon: Icon.privacy },
  { key: "billing", label: "Billing", Icon: Icon.billing },
  { key: "usage", label: "Usage", Icon: Icon.usage },
  { key: "capabilities", label: "Capabilities", Icon: Icon.capabilities },
  { key: "connectors", label: "Connectors", Icon: Icon.connectors },
];

/* --- Shared primitives ---------------------------------------------------- */

function SectionTitle({ children, badge }: { children: ReactNode; badge?: string }) {
  return (
    <div className="mb-5 flex items-center gap-2.5">
      <h2 className="font-display text-xl font-semibold tracking-tight text-foreground">{children}</h2>
      {badge && (
        <span className="rounded-full border border-accent/40 px-2 py-0.5 font-mono text-[10px] uppercase tracking-widest text-accent">
          {badge}
        </span>
      )}
    </div>
  );
}

function Row({
  label,
  hint,
  children,
  stacked,
}: {
  label: string;
  hint?: ReactNode;
  children?: ReactNode;
  stacked?: boolean;
}) {
  return (
    <div className="border-b border-border-soft py-5 last:border-b-0">
      <div className={stacked ? "space-y-3" : "flex items-center justify-between gap-4"}>
        <div className="min-w-0">
          <p className="text-sm font-medium text-foreground">{label}</p>
          {hint && <p className="mt-1 text-[13px] leading-relaxed text-muted">{hint}</p>}
        </div>
        {children && <div className={stacked ? "" : "shrink-0"}>{children}</div>}
      </div>
    </div>
  );
}

function Field({
  value,
  onChange,
  placeholder,
}: {
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
}) {
  return (
    <input
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      className="w-full min-w-0 rounded-lg border border-border-soft bg-raised px-3 py-2 text-sm text-foreground outline-none transition-colors placeholder:text-faint focus:border-border sm:w-64"
    />
  );
}

function Select({
  value,
  onChange,
  options,
}: {
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <div className="relative inline-block">
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="cursor-pointer appearance-none rounded-lg border border-border-soft bg-raised py-2 pl-3 pr-9 text-sm text-foreground outline-none transition-colors hover:border-border focus:border-border"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      <svg
        viewBox="0 0 24 24"
        fill="none"
        width="14"
        height="14"
        className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-faint"
      >
        <path d="M6 9l6 6 6-6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </div>
  );
}

function Toggle({
  defaultOn = false,
  checked,
  onChange,
}: {
  defaultOn?: boolean;
  checked?: boolean;
  onChange?: (v: boolean) => void;
}) {
  const [internal, setInternal] = useState(defaultOn);
  const on = checked ?? internal;
  return (
    <button
      role="switch"
      aria-checked={on}
      onClick={() => {
        const next = !on;
        if (checked === undefined) setInternal(next);
        onChange?.(next);
      }}
      className={`relative h-6 w-11 shrink-0 rounded-full transition-colors ${
        on ? "bg-foreground" : "bg-raised border border-border"
      }`}
    >
      <span
        className={`absolute top-1/2 h-4 w-4 -translate-y-1/2 rounded-full transition-all ${
          on ? "left-[22px] bg-void" : "left-1 bg-muted"
        }`}
      />
    </button>
  );
}

function Meter({ pct }: { pct: number }) {
  const clamped = Math.max(0, Math.min(100, pct));
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-raised">
      <div className="h-full rounded-full bg-foreground" style={{ width: `${clamped}%` }} />
    </div>
  );
}

function UsageLine({
  label,
  hint,
  pct,
  used,
}: {
  label: string;
  hint?: string;
  pct: number;
  used: string;
}) {
  return (
    <div className="grid grid-cols-1 items-center gap-2 py-4 sm:grid-cols-[minmax(0,180px)_1fr_auto] sm:gap-4">
      <div className="min-w-0">
        <p className="text-sm font-medium text-foreground">{label}</p>
        {hint && <p className="mt-0.5 text-[12px] text-muted">{hint}</p>}
      </div>
      <Meter pct={pct} />
      <span className="text-right text-[13px] tabular-nums text-muted">{used}</span>
    </div>
  );
}

function DangerButton({
  children,
  onClick,
  disabled,
  title,
}: {
  children: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
  title?: string;
}) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      title={title}
      className="rounded-lg border border-border px-4 py-2 text-sm font-medium text-foreground transition-colors hover:border-muted hover:bg-raised disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:border-border disabled:hover:bg-transparent"
    >
      {children}
    </button>
  );
}

/* --- Sections ------------------------------------------------------------- */

const WORK_OPTIONS = [
  "Engineering",
  "Design",
  "Product",
  "Research",
  "Writing",
  "Student",
  "Founder",
  "Other",
].map((w) => ({ value: w, label: w }));

const APPEARANCE_OPTIONS: { k: Preferences["appearance"]; el: ReactNode; title: string }[] = [
  { k: "system", el: <Icon.monitor />, title: "Match system" },
  { k: "light", el: <Icon.sun />, title: "Light" },
  { k: "dark", el: <Icon.moon />, title: "Dark" },
];

function GeneralSection() {
  const [profile, setProfile] = useState<ProfileForm>(DEFAULT_PROFILE);
  const [prefs, setPrefs] = useState<Preferences>(DEFAULT_PREFERENCES);
  const [dirty, setDirty] = useState(false);
  const [justSaved, setJustSaved] = useState(false);
  const [inferred, setInferred] = useState<UserProfile | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  // Load persisted values on mount, plus Ember's inferred profile from the API.
  // The name and the instructions live on the server, where every reply reads
  // them; earlier versions kept them only in this browser, so carry those over.
  useEffect(() => {
    const local = loadProfile();
    setProfile(local);
    setPrefs(loadPreferences());
    getUserProfile()
      .then(setInferred)
      .catch(() => setInferred(null));
    getMyProfile()
      .then((server) => {
        const carry: { display_name?: string; reply_style?: string } = {};
        if (!server.display_name && local.callYou.trim()) carry.display_name = local.callYou;
        if (!server.reply_style && local.instructions.trim()) carry.reply_style = local.instructions;
        if (Object.keys(carry).length) updateMyProfile(carry).catch(() => {});
        setProfile((p) => ({
          ...p,
          callYou: server.display_name ?? p.callYou,
          instructions: server.reply_style ?? p.instructions,
        }));
      })
      .catch(() => {
        /* show what this browser has */
      });
  }, []);

  const editProfile = (patch: Partial<ProfileForm>) => {
    setProfile((p) => ({ ...p, ...patch }));
    setDirty(true);
    setJustSaved(false);
  };

  const commitProfile = async () => {
    saveProfile(profile);
    setSaveError(null);
    try {
      await updateMyProfile({ display_name: profile.callYou, reply_style: profile.instructions });
    } catch {
      setSaveError("Couldn't save to Ember. Try again in a moment.");
      return;
    }
    setDirty(false);
    setJustSaved(true);
    setTimeout(() => setJustSaved(false), 2200);
  };

  // Preferences apply immediately (theme/font/motion take effect app-wide).
  const setPref = (patch: Partial<Preferences>) => {
    const next = { ...prefs, ...patch };
    setPrefs(next);
    savePreferences(next);
  };

  const initial = (profile.fullName || profile.callYou || "?").trim().charAt(0).toUpperCase();

  return (
    <div>
      <SectionTitle>Profile</SectionTitle>
      <Row label="Avatar" hint="Shown on your reflections.">
        <span className="grid h-11 w-11 place-items-center rounded-full border border-border bg-raised text-sm font-semibold text-foreground">
          {initial}
        </span>
      </Row>
      <Row label="Full name">
        <Field value={profile.fullName} onChange={(v) => editProfile({ fullName: v })} placeholder="Your name" />
      </Row>
      <Row label="What should Ember call you?">
        <Field value={profile.callYou} onChange={(v) => editProfile({ callYou: v })} placeholder="A nickname" />
      </Row>
      <Row label="What best describes your work?">
        <Select value={profile.work} onChange={(v) => editProfile({ work: v })} options={WORK_OPTIONS} />
      </Row>
      <Row
        label="Instructions for Ember"
        hint="How Ember should reply. It reads this before every answer."
        stacked
      >
        <textarea
          value={profile.instructions}
          onChange={(e) => editProfile({ instructions: e.target.value })}
          placeholder="e.g. keep reflections short and gentle"
          rows={3}
          className="w-full resize-none rounded-lg border border-border-soft bg-raised px-3 py-2 text-sm text-foreground outline-none transition-colors placeholder:text-faint focus:border-border"
        />
      </Row>

      {/* Save affordance — only when there are unsaved edits */}
      <div className="flex items-center justify-end gap-3 py-4">
        {saveError && <span role="alert" className="text-[13px] text-muted">{saveError}</span>}
        {justSaved && <span className="text-[13px] text-muted">Saved.</span>}
        <button
          onClick={commitProfile}
          disabled={!dirty}
          className={`rounded-lg px-4 py-2 text-sm font-medium transition ${
            dirty
              ? "bg-foreground text-void hover:scale-[1.03]"
              : "cursor-not-allowed border border-border-soft text-faint"
          }`}
        >
          Save changes
        </button>
      </div>

      <div className="h-6" />
      <SectionTitle>Preferences</SectionTitle>
      <Row label="Appearance" hint="Light, dark, or follow your system.">
        <div className="flex items-center gap-1 rounded-lg border border-border-soft bg-raised p-1">
          {APPEARANCE_OPTIONS.map((o) => {
            const active = prefs.appearance === o.k;
            return (
              <button
                key={o.k}
                title={o.title}
                aria-pressed={active}
                onClick={() => setPref({ appearance: o.k })}
                className={`grid h-8 w-8 place-items-center rounded-md transition-colors ${
                  active ? "bg-foreground text-void" : "text-muted hover:text-foreground"
                }`}
              >
                {o.el}
              </button>
            );
          })}
        </div>
      </Row>
      <Row label="Interface font" hint="Applies across Ember.">
        <Select
          value={prefs.font}
          onChange={(v) => setPref({ font: v as Preferences["font"] })}
          options={[
            { value: "sans", label: "Ember Sans" },
            { value: "system", label: "System" },
            { value: "mono", label: "Mono" },
          ]}
        />
      </Row>
      <Row label="Motion" hint="Interface transitions and hover animations.">
        <Toggle checked={prefs.motion === "full"} onChange={(v) => setPref({ motion: v ? "full" : "reduced" })} />
      </Row>

      <div className="h-6" />
      <SectionTitle>What Ember has learned about you</SectionTitle>
      <p className="-mt-2 mb-4 text-[13px] text-muted">
        Inferred from how you talk — Ember updates this over time.
      </p>
      {inferred ? (
        <dl className="grid gap-px overflow-hidden rounded-xl border border-border-soft bg-border-soft sm:grid-cols-3">
          {[
            ["Language", inferred.preferred_language],
            ["Tone", inferred.asking_tone],
            ["Style", inferred.user_style],
          ].map(([k, v]) => (
            <div key={k} className="bg-surface px-4 py-3">
              <dt className="font-mono text-[10px] uppercase tracking-widest text-faint">{k}</dt>
              <dd className="mt-1 text-sm capitalize text-foreground">{v || "—"}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="text-[13px] text-faint">
          Nothing learned yet — keep chatting in Reflect and Ember will pick up your style.
        </p>
      )}
    </div>
  );
}

/**
 * Machines signed in through `ember login` — a terminal or an editor holding a
 * long-lived API key. The keys themselves can never be shown again, so each one
 * is identified by the label it asked under and the first few characters.
 *
 * This is the only place a key can be taken back, which makes it the answer to
 * "I lost that laptop".
 */
const HOURS = Array.from({ length: 24 }, (_, h) => ({
  value: String(h),
  label: new Date(2000, 0, 1, h).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" }),
}));

// Must match backend/agent/meeting_brief.py LEAD_CHOICES.
const BRIEF_LEADS = [
  { value: "0", label: "Off" },
  { value: "5", label: "5 min before" },
  { value: "10", label: "10 min before" },
  { value: "15", label: "15 min before" },
  { value: "30", label: "30 min before" },
  { value: "60", label: "1 hour before" },
];

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].map((d, i) => ({
  value: String(i),
  label: d,
}));

function WhatsAppSection() {
  const [status, setStatus] = useState<WhatsAppStatus | null>(null);
  const [code, setCode] = useState<WhatsAppLinkCode | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = () =>
    getWhatsApp()
      .then((s) => {
        setStatus(s);
        if (s.linked) setCode(null);
      })
      .catch(() => setError("Couldn't load your WhatsApp settings."));

  useEffect(() => {
    refresh();
  }, []);

  // While a code is showing, look for the link to complete.
  useEffect(() => {
    if (!code) return;
    const t = setInterval(refresh, 3000);
    return () => clearInterval(t);
  }, [code]);

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(humanize(e, "Couldn't save that. Try again."));
    } finally {
      setBusy(false);
    }
  }

  const linked = status?.linked;

  return (
    <>
      <SectionTitle>WhatsApp</SectionTitle>
      <p className="-mt-2 mb-2 text-[13px] leading-relaxed text-muted">
        Message Ember on WhatsApp to remember something, ask what it knows, set a reminder, log a decision or get a
        brief before a meeting. Reminders and briefs can come to WhatsApp too.
        {status?.scope === "tasks" && " On WhatsApp, Ember sticks to these; the app does everything else."}
      </p>

      {error && <p className="mb-2 text-[13px] text-foreground">{error}</p>}

      {!status ? (
        !error && <p className="py-6 text-[13px] text-faint">Loading…</p>
      ) : !status.configured ? (
        <p className="py-4 text-[13px] text-muted">
          WhatsApp isn&apos;t available on this Ember yet. Whoever runs it needs to connect a WhatsApp Business
          number first.
        </p>
      ) : linked ? (
        <>
          <Row label="Linked number" hint={linked.linked_at ? `Since ${new Date(linked.linked_at).toLocaleDateString()}.` : undefined}>
            <div className="flex items-center gap-3">
              <span className="font-mono text-[13px] text-foreground">{linked.label}</span>
              <DangerButton
                disabled={busy}
                onClick={async () => {
                  const ok = await confirmAction({
                    title: "Disconnect WhatsApp?",
                    body: "Ember will stop messaging this number.",
                    confirmLabel: "Disconnect",
                    danger: true,
                  });
                  if (ok) run(async () => setStatus(await unlinkWhatsApp()));
                }}
              >
                Disconnect
              </DangerButton>
            </div>
          </Row>
          <Row label="Reminders on WhatsApp" hint="Commitment reminders, the morning summary and the weekly review nudge.">
            <Toggle
              checked={linked.reminders_enabled}
              onChange={(v) => run(async () => setStatus(await updateWhatsApp({ reminders_enabled: v })))}
            />
          </Row>
          <Row label="Meeting briefs on WhatsApp" hint="The brief before a meeting, and the question after it. Reply to that question and it becomes the meeting's note.">
            <Toggle
              checked={linked.briefs_enabled}
              onChange={(v) => run(async () => setStatus(await updateWhatsApp({ briefs_enabled: v })))}
            />
          </Row>
          <Row
            label="When Ember can write first"
            hint={
              status.templates
                ? "Any time. Within 24 hours of your last message it writes freely; after that it uses a short approved message."
                : "Only within 24 hours of your last message to Ember there, which is WhatsApp's rule. Outside that, reminders stay in the app."
            }
          >
            <span className="font-mono text-[12px] text-faint">{linked.window_open ? "window open" : "window closed"}</span>
          </Row>
          <Row label="Conversation" hint="What you and Ember say on WhatsApp is kept as a chat here too.">
            <Link href={`/reflect?chat=${encodeURIComponent(linked.thread_id)}`} className="text-[13px] text-foreground underline-offset-4 hover:underline">
              Open
            </Link>
          </Row>
        </>
      ) : (
        <Row
          label="Connect your number"
          hint={
            code
              ? `Send this message to Ember${status.number ? ` at ${status.number}` : ""} from your WhatsApp. The code works once, for 15 minutes.`
              : "Ember gives you a one-time code to send from WhatsApp. That's how it knows the number is yours."
          }
        >
          {code ? (
            <div className="flex flex-col items-end gap-2">
              <span className="rounded-lg border border-border px-3 py-1.5 font-mono text-[14px] tracking-wider text-foreground">
                {code.message}
              </span>
              {code.wa_link && (
                <a href={code.wa_link} target="_blank" rel="noreferrer" className="text-[13px] text-foreground underline-offset-4 hover:underline">
                  Open WhatsApp with it filled in
                </a>
              )}
            </div>
          ) : (
            <DangerButton disabled={busy} onClick={() => run(async () => setCode(await createWhatsAppLinkCode()))}>
              Get a code
            </DangerButton>
          )}
        </Row>
      )}
    </>
  );
}

function RemindersSection() {
  const [settings, setSettings] = useState<ReminderSettings | null>(null);
  const [device, setDevice] = useState<PushState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  useEffect(() => {
    getReminderSettings()
      .then(setSettings)
      .catch(() => setError("Couldn't load your reminder settings."));
    pushState().then(setDevice).catch(() => setDevice("unsupported"));
  }, []);

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      await fn();
    } catch (e) {
      setError(humanize(e, "Couldn't save that. Try again."));
    } finally {
      setBusy(false);
    }
  }

  const save = (u: Parameters<typeof updateReminderSettings>[0]) =>
    run(async () => setSettings(await updateReminderSettings(u)));

  const turnOn = () =>
    run(async () => {
      setSettings(await enablePush());
      setDevice("on");
      notifyPushChanged();
      setNote("Notifications are on for this browser.");
    });

  const turnOff = () =>
    run(async () => {
      const next = await disablePush();
      if (next) setSettings(next);
      setDevice(await pushState());
      notifyPushChanged();
    });

  const test = () =>
    run(async () => {
      const { pushed } = await sendTestNotification();
      setNote(
        pushed
          ? `Sent to ${pushed} ${pushed === 1 ? "device" : "devices"}. It should appear in a few seconds.`
          : "Sent. No device has notifications on, so it's only in the bell in the sidebar.",
      );
    });

  const removeDevice = (id: string) =>
    run(async () => {
      setSettings(await removePushDevice(id));
      setDevice(await pushState());
      notifyPushChanged();
    });

  const tz = browserTimeZone();

  return (
    <>
      <SectionTitle>Reminders</SectionTitle>
      <p className="-mt-2 mb-2 text-[13px] leading-relaxed text-muted">
        Ember reminds you of commitments at the time you set, and can send a short summary of what&apos;s due each
        morning. Ask in a chat (&quot;remind me at 5 to call Neha&quot;) or use remind on the Commitments page.
      </p>

      {error && <p className="mb-2 text-[13px] text-foreground">{error}</p>}
      {note && <p className="mb-2 text-[13px] text-muted">{note}</p>}

      {!settings ? (
        !error && <p className="py-6 text-[13px] text-faint">Loading…</p>
      ) : (
        <>
          <Row label="Reminders" hint="Off means nothing is sent, and reminders that come due meanwhile are skipped.">
            <Toggle checked={settings.enabled} onChange={(v) => save({ enabled: v })} />
          </Row>
          <Row
            label="Morning summary"
            hint="What's due today and what's overdue, once a day. Not sent on days with nothing due."
          >
            <div className="flex items-center gap-3">
              <Select
                value={String(settings.digest_hour)}
                onChange={(v) => save({ digest_hour: Number(v) })}
                options={HOURS}
              />
              <Toggle
                checked={settings.digest_enabled && settings.enabled}
                onChange={(v) => save(v && !settings.enabled ? { digest_enabled: true, enabled: true } : { digest_enabled: v })}
              />
            </div>
          </Row>
          <Row
            label="Weekly review"
            hint="A nudge to close out the week, unless it's already reviewed."
          >
            <div className="flex flex-wrap items-center justify-end gap-3">
              <Select
                value={String(settings.review_day)}
                onChange={(v) => save({ review_day: Number(v) })}
                options={DAYS}
              />
              <Select
                value={String(settings.review_hour)}
                onChange={(v) => save({ review_hour: Number(v) })}
                options={HOURS}
              />
              <Toggle
                checked={settings.review_enabled && settings.enabled}
                onChange={(v) => save(v && !settings.enabled ? { review_enabled: true, enabled: true } : { review_enabled: v })}
              />
            </div>
          </Row>
          <Row
            label="Meeting briefs"
            hint="Before a meeting with someone Ember knows: who they are, what you promised them, and your note from last time. Needs a calendar."
          >
            <Select
              value={String(settings.brief_lead_minutes)}
              onChange={(v) => save(Number(v) && !settings.enabled ? { brief_lead_minutes: Number(v), enabled: true } : { brief_lead_minutes: Number(v) })}
              options={BRIEF_LEADS}
            />
          </Row>
          <Row label="After meetings" hint="Ask how it went, so the note is there next time. Only for meetings with someone Ember knows.">
            <Toggle
              checked={settings.followup_enabled && settings.enabled}
              onChange={(v) => save(v && !settings.enabled ? { followup_enabled: true, enabled: true } : { followup_enabled: v })}
            />
          </Row>
          <Row
            label="Time zone"
            hint={
              settings.timezone
                ? `Reminders and the summary follow ${settings.timezone}.`
                : "Not known yet. Without it there's no morning summary."
            }
          >
            {tz && tz !== settings.timezone && (
              <DangerButton disabled={busy} onClick={() => save({ timezone: tz })}>
                Use {tz}
              </DangerButton>
            )}
          </Row>
          <Row
            label="Notifications on this browser"
            hint={
              device === "unsupported"
                ? "This browser can't receive notifications here. They still show in the bell in the sidebar."
                : device === "denied"
                  ? "Blocked in this browser's site settings. Allow notifications for this site, then turn them on here."
                  : !settings.push_available
                    ? "The server can't send notifications right now."
                    : "Reminders arrive even when Ember isn't open. They go through the browser's push service, encrypted."
            }
          >
            {device === "on" ? (
              <DangerButton disabled={busy} onClick={turnOff}>
                Turn off
              </DangerButton>
            ) : (
              device !== "unsupported" &&
              settings.push_available && (
                <DangerButton disabled={busy || device === "denied"} onClick={turnOn}>
                  {busy ? "Working…" : "Turn on"}
                </DangerButton>
              )
            )}
          </Row>
          <Row label="Send a test" hint="See how a reminder will look.">
            <DangerButton disabled={busy} onClick={test}>
              Send
            </DangerButton>
          </Row>

          {settings.devices.length > 0 && (
            <div className="mt-6">
              <p className="mb-1 font-mono text-[10px] uppercase tracking-widest text-faint">Devices with notifications on</p>
              {settings.devices.map((d) => (
                <Row
                  key={d.id}
                  label={d.label}
                  hint={d.last_sent_at ? `Last notified ${fmtDeviceDate(d.last_sent_at)}` : "Nothing sent yet"}
                >
                  <DangerButton disabled={busy} onClick={() => removeDevice(d.id)}>
                    Remove
                  </DangerButton>
                </Row>
              ))}
            </div>
          )}
        </>
      )}
    </>
  );
}

const ICAL_HELP: { name: string; steps: string }[] = [
  { name: "Google Calendar", steps: "On the web: Settings, pick the calendar, Integrate calendar, then copy \"Secret address in iCal format\"." },
  { name: "Outlook", steps: "Settings, Calendar, Shared calendars, Publish a calendar, choose \"Can view all details\", then copy the ICS link." },
  { name: "Apple iCloud", steps: "In Calendar, share the calendar, turn on Public Calendar, then copy the link (it starts with webcal://)." },
  { name: "Proton Calendar", steps: "Settings, Calendars, Share, then create a link to share with anyone and copy it." },
];

function CalendarSection() {
  const [feeds, setFeeds] = useState<CalendarFeedInfo[] | null>(null);
  const [exportOn, setExportOn] = useState(false);
  const [exportUrl, setExportUrl] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    getCalendar()
      .then((c) => {
        setFeeds(c.feeds);
        setExportOn(c.export_enabled);
      })
      .catch(() => setError("Couldn't load your calendars."));
  }, []);

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(humanize(e, "Something went wrong. Try again."));
    } finally {
      setBusy(null);
    }
  }

  const add = () =>
    run("add", async () => {
      const f = await addCalendarFeed(url.trim(), label.trim() || undefined);
      setFeeds((prev) => [...(prev ?? []), f]);
      setUrl("");
      setLabel("");
    });

  const sync = (id: string) =>
    run(`sync-${id}`, async () => {
      const f = await syncCalendarFeed(id);
      setFeeds((prev) => (prev ?? []).map((x) => (x.id === id ? f : x)));
    });

  const remove = async (f: CalendarFeedInfo) => {
    const ok = await confirmAction({
      title: `Stop following ${f.label}?`,
      body: "Its events leave Ember.",
      confirmLabel: "Stop following",
      danger: true,
    });
    if (!ok) return;
    return run(`remove-${f.id}`, async () => {
      await removeCalendarFeed(f.id);
      setFeeds((prev) => (prev ?? []).filter((x) => x.id !== f.id));
    });
  };

  const makeLink = () =>
    run("export", async () => {
      const { url: link } = await createCalendarExport();
      setExportUrl(link);
      setExportOn(true);
      setCopied(false);
    });

  const turnOff = () =>
    run("export-off", async () => {
      await disableCalendarExport();
      setExportOn(false);
      setExportUrl(null);
    });

  const isLocal = exportUrl ? /\/\/(localhost|127\.|\[::1\])/.test(exportUrl) : false;

  return (
    <>
      <SectionTitle>Calendar</SectionTitle>
      <p className="-mt-2 mb-2 text-[13px] leading-relaxed text-muted">
        Add a calendar by its secret iCal link. Ember checks it every 30 minutes and keeps each event&apos;s title,
        place and time. Your schedule then shows on Today, in the morning summary and the weekly review, and Ember
        knows it in chats. Ember can read calendars but not change them.
      </p>
      {error && <p className="mb-2 text-[13px] text-foreground">{error}</p>}

      {feeds === null ? (
        !error && <p className="py-6 text-[13px] text-faint">Loading…</p>
      ) : (
        <>
          {feeds.map((f) => (
            <Row
              key={f.id}
              label={f.label}
              hint={
                f.last_error ? (
                  <span className="text-foreground">{f.last_error}</span>
                ) : (
                  `${f.host} · ${f.event_count} ${f.event_count === 1 ? "event" : "events"}${
                    f.last_synced_at ? ` · checked ${fmtDeviceDate(f.last_synced_at)}` : ""
                  }`
                )
              }
            >
              <div className="flex gap-2">
                <DangerButton disabled={busy !== null} onClick={() => sync(f.id)}>
                  {busy === `sync-${f.id}` ? "Checking…" : "Check now"}
                </DangerButton>
                <DangerButton disabled={busy !== null} onClick={() => remove(f)}>
                  Remove
                </DangerButton>
              </div>
            </Row>
          ))}

          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (url.trim()) add();
            }}
            className="border-b border-border-soft py-5"
          >
            <p className="text-sm font-medium text-foreground">Add a calendar</p>
            <p className="mt-1 text-[13px] text-muted">The link is like a password to the calendar. Ember stores it encrypted.</p>
            <div className="mt-3 flex flex-col gap-2 sm:flex-row">
              <input
                type="url"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://… or webcal://…"
                autoComplete="off"
                spellCheck={false}
                aria-label="iCal link"
                className="min-w-0 flex-1 rounded-lg border border-border-soft bg-raised px-3 py-2 text-sm text-foreground outline-none placeholder:text-faint focus:border-border"
              />
              <input
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder="Name (optional)"
                maxLength={80}
                aria-label="Calendar name"
                className="rounded-lg border border-border-soft bg-raised px-3 py-2 text-sm text-foreground outline-none placeholder:text-faint focus:border-border sm:w-40"
              />
              <DangerButton disabled={busy !== null || !url.trim()}>{busy === "add" ? "Checking…" : "Add"}</DangerButton>
            </div>
            <details className="mt-3 text-[13px] text-muted">
              <summary className="cursor-pointer text-faint hover:text-foreground">Where do I find the iCal link?</summary>
              <ul className="mt-2 space-y-1.5">
                {ICAL_HELP.map((h) => (
                  <li key={h.name}>
                    <span className="text-foreground">{h.name}:</span> {h.steps}
                  </li>
                ))}
              </ul>
            </details>
          </form>

          <div className="mt-8">
            <SectionTitle>Commitments in your calendar</SectionTitle>
            <p className="-mt-2 mb-2 text-[13px] leading-relaxed text-muted">
              A private link your calendar app can subscribe to: due dates show as all-day events, reminders as timed
              ones. Anyone with the link can see them, so keep it to yourself.
            </p>
            <Row
              label={exportOn ? "On" : "Off"}
              hint={
                exportUrl
                  ? "Copy it now: for your safety Ember can't show this link again, only make a new one."
                  : exportOn
                    ? "Lost the link? Make a new one; the old one stops working."
                    : "Make a link, then add it to your calendar app as a subscription (\"From URL\")."
              }
            >
              <div className="flex gap-2">
                <DangerButton disabled={busy !== null} onClick={makeLink}>
                  {exportOn ? "New link" : "Make a link"}
                </DangerButton>
                {exportOn && (
                  <DangerButton disabled={busy !== null} onClick={turnOff}>
                    Turn off
                  </DangerButton>
                )}
              </div>
            </Row>
            {exportUrl && (
              <div className="mt-3 rounded-xl border border-border-soft bg-surface p-4">
                <p className="break-all font-mono text-[12px] text-foreground">{exportUrl}</p>
                <div className="mt-3 flex items-center gap-3">
                  <DangerButton
                    onClick={() =>
                      navigator.clipboard
                        .writeText(exportUrl)
                        .then(() => setCopied(true))
                        .catch(() => setError("Couldn't copy. Select the link and copy it."))
                    }
                  >
                    {copied ? "Copied" : "Copy"}
                  </DangerButton>
                  {isLocal && (
                    <p className="text-[12px] text-muted">
                      This server is on your own computer, so online calendars can&apos;t reach the link until Ember
                      runs at a public address.
                    </p>
                  )}
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </>
  );
}

function TrustedDevices() {
  const [devices, setDevices] = useState<ApiKeyRecord[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);

  useEffect(() => {
    getApiKeys()
      .then((all) => setDevices(all.filter((d) => !d.scope)))
      .catch(() => setError("Couldn't load your devices."));
  }, []);

  const revoke = async (device: ApiKeyRecord) => {
    const name = device.label ?? device.prefix;
    const ok = await confirmAction({
      title: `Sign out ${name}?`,
      body: "It stops working immediately.",
      confirmLabel: "Sign out",
      danger: true,
    });
    if (!ok) return;
    setRevoking(device.id);
    try {
      await revokeApiKey(device.id);
      setDevices((current) => (current ?? []).filter((d) => d.id !== device.id));
    } catch (e) {
      toastError(e, "Couldn't sign that device out. Try again.");
    } finally {
      setRevoking(null);
    }
  };

  return (
    <>
      <SectionTitle>Trusted devices</SectionTitle>
      <p className="-mt-2 mb-4 text-[13px] text-muted">
        Terminals and editors signed in to your account. Each has the same access you do.
      </p>

      {error && (
        <div className="rounded-xl border border-border-soft bg-surface p-8 text-center text-[13px] text-faint">
          {error}
        </div>
      )}

      {!error && devices === null && (
        <div className="rounded-xl border border-border-soft bg-surface p-8 text-center text-[13px] text-faint">
          Loading…
        </div>
      )}

      {!error && devices?.length === 0 && (
        <div className="rounded-xl border border-border-soft bg-surface p-8 text-center text-[13px] text-faint">
          No trusted devices. Run <span className="font-mono text-muted">ember login</span> in a terminal to connect one.
        </div>
      )}

      {!error &&
        devices?.map((device) => (
          <Row
            key={device.id}
            label={device.label ?? "Unnamed device"}
            hint={
              <>
                <span className="font-mono">{device.prefix}…</span>
                {device.last_used_at ? ` · last used ${fmtDeviceDate(device.last_used_at)}` : " · never used"}
              </>
            }
          >
            <DangerButton onClick={() => revoke(device)} disabled={revoking === device.id}>
              {revoking === device.id ? "Signing out…" : "Sign out"}
            </DangerButton>
          </Row>
        ))}
    </>
  );
}

/** Timestamps come back as naive UTC; say so explicitly or the browser reads them as local. */
function fmtDeviceDate(iso: string): string {
  const when = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
  return Number.isNaN(when.getTime()) ? "unknown" : when.toLocaleDateString();
}

function AccountSection() {
  const { data: session } = useSession();
  const [deleting, setDeleting] = useState(false);

  const handleLogOut = () => signOut({ callbackUrl: "/login" });

  const handleDeleteAccount = async () => {
    const ok = await confirmAction({
      title: "Delete your account?",
      body: "Your account and everything Ember remembers about you are deleted for good. This can't be undone.",
      confirmLabel: "Delete account",
      danger: true,
    });
    if (!ok) return;
    setDeleting(true);
    try {
      await deleteAccount();
      await signOut({ callbackUrl: "/login" });
    } catch (e) {
      setDeleting(false);
      toastError(e, "Couldn't delete your account. Try again.");
    }
  };

  return (
    <div>
      <SectionTitle>Account</SectionTitle>
      <Row label="Email">
        <span className="text-sm text-muted">{session?.user?.email || "—"}</span>
      </Row>
      <Row label="Log out">
        <DangerButton onClick={handleLogOut}>Log out</DangerButton>
      </Row>
      <Row label="Delete account" hint="Permanently deletes your account and everything Ember remembers about you.">
        <DangerButton onClick={handleDeleteAccount} disabled={deleting}>
          {deleting ? "Deleting…" : "Delete account"}
        </DangerButton>
      </Row>

      <div className="h-10" />
      <TrustedDevices />
    </div>
  );
}

function UsageSection() {
  const [stats, setStats] = useState<TokenStat[] | null>(null);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");

  useEffect(() => {
    let alive = true;
    Promise.all([getTokenStats(), getModels().catch(() => [] as ModelInfo[])])
      .then(([s, m]) => {
        if (!alive) return;
        setStats(s);
        setModels(m);
        setStatus("ready");
      })
      .catch(() => alive && setStatus("error"));
    return () => {
      alive = false;
    };
  }, []);

  // A stored model_key -> display label. Known keys use the model's label;
  // raw provider slugs (e.g. "mistralai/mistral-medium-3.5-128b") get their
  // provider prefix stripped so they read cleanly.
  const labelFor = (key: string) => {
    const known = models.find((m) => m.key === key)?.label;
    if (known) return known;
    return key.includes("/") ? key.split("/").pop()! : key;
  };

  const totalIn = stats?.reduce((a, s) => a + s.tokens_in, 0) ?? 0;
  const totalOut = stats?.reduce((a, s) => a + s.tokens_out, 0) ?? 0;
  const total = totalIn + totalOut;

  // Aggregate per display label (merges duplicate keys), busiest first;
  // bars scale to the busiest model.
  const agg = new Map<string, number>();
  for (const s of stats ?? []) {
    const label = labelFor(s.model);
    agg.set(label, (agg.get(label) ?? 0) + s.tokens_in + s.tokens_out);
  }
  const byModel = [...agg.entries()]
    .map(([label, tokens]) => ({ label, tokens }))
    .sort((a, b) => b.tokens - a.tokens);
  const maxTokens = byModel.reduce((m, r) => Math.max(m, r.tokens), 0) || 1;

  return (
    <div>
      <SectionTitle badge="Pro">Plan usage limits</SectionTitle>
      <UsageLine label="Current session" hint="Resets in 4 hr 36 min" pct={13} used="13% used" />

      <div className="h-8" />
      <SectionTitle>Token generation</SectionTitle>
      <p className="-mt-2 mb-5 text-[13px] text-muted">
        Real tokens Ember has generated for you, aggregated across all conversations.
      </p>

      {status === "error" && (
        <div className="rounded-xl border border-border-soft bg-surface p-6 text-[13px] text-muted">
          Couldn&apos;t load your usage right now. Try again in a moment.
        </div>
      )}

      {status === "loading" && (
        <p className="font-mono text-[13px] text-faint">Gathering usage…</p>
      )}

      {status === "ready" && (
        <>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            {[
              { k: "Total tokens", v: fmtTokens(total) },
              { k: "Input", v: fmtTokens(totalIn) },
              { k: "Output", v: fmtTokens(totalOut) },
            ].map((t) => (
              <div key={t.k} className="rounded-xl border border-border-soft bg-surface p-4">
                <p className="font-mono text-[11px] uppercase tracking-widest text-faint">{t.k}</p>
                <p className="mt-2 font-display text-2xl font-semibold tabular-nums text-foreground">{t.v}</p>
              </div>
            ))}
          </div>

          <p className="mb-1 mt-6 text-[13px] font-medium text-foreground">By model</p>
          {byModel.length === 0 ? (
            <p className="py-4 text-[13px] text-faint">
              No tokens generated yet. Start a conversation in Reflect.
            </p>
          ) : (
            <div>
              {byModel.map((m) => (
                <UsageLine
                  key={m.label}
                  label={m.label}
                  pct={(m.tokens / maxTokens) * 100}
                  used={`${fmtTokens(m.tokens)} tokens`}
                />
              ))}
            </div>
          )}

          <div className="mt-4 flex items-center gap-2 text-[12px] text-faint">
            <span className="h-1.5 w-1.5 rounded-full bg-accent" />
            Live · updated just now
          </div>
        </>
      )}

      <div className="h-8" />
      <SectionTitle>Usage credits</SectionTitle>
      <Row label="Keep going past your limit" hint="Turn on usage credits to keep using Ember if you hit a limit.">
        <Toggle />
      </Row>
    </div>
  );
}

function PrivacySection() {
  const [exporting, setExporting] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [cleared, setCleared] = useState(false);
  const [importing, setImporting] = useState(false);
  const importFileRef = useRef<HTMLInputElement>(null);

  const handleImport = async (file: File | undefined) => {
    if (!file) return;
    const ok = await confirmAction({
      title: "Import this file?",
      body: "It only adds to your account. Nothing you already have changes.",
      confirmLabel: "Import",
    });
    if (!ok) {
      if (importFileRef.current) importFileRef.current.value = "";
      return;
    }
    setImporting(true);
    try {
      const summary = await importUserData(file);
      toast(
        `${summary.projects} projects, ${summary.chats} chats (${summary.messages} messages), ` +
          `${summary.semantic_facts} memories and ${summary.procedural_workflows} workflows.`,
        { title: "Import done", tone: "done", duration: 8000 },
      );
    } catch (e) {
      toastError(e, "Couldn't import that file. Check it's an Ember export and try again.");
    } finally {
      setImporting(false);
      if (importFileRef.current) importFileRef.current.value = "";
    }
  };

  const handleExport = async () => {
    setExporting(true);
    try {
      const blob = await exportUserData();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "ember-data-export.json";
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      toastError(e, "Couldn't export your data. Try again.");
    } finally {
      setExporting(false);
    }
  };

  const handleClearMemory = async () => {
    const ok = await confirmAction({
      title: "Forget every memory?",
      body: "Everything Ember has learned about you is deleted. Chats stay. This can't be undone.",
      confirmLabel: "Forget everything",
      danger: true,
    });
    if (!ok) return;
    setClearing(true);
    try {
      await clearAllMemory();
      setCleared(true);
      setTimeout(() => setCleared(false), 2200);
    } catch (e) {
      toastError(e, "Couldn't clear your memory. Try again.");
    } finally {
      setClearing(false);
    }
  };

  return (
    <div>
      <SectionTitle>Privacy</SectionTitle>
      <Row label="Remember what matters" hint="Let Ember keep facts, patterns, and context across chats.">
        <Toggle defaultOn />
      </Row>
      <Row label="Proactive resurfacing" hint="Ember can gently bring back a memory when it's relevant.">
        <Toggle defaultOn />
      </Row>
      <Row label="Improve Ember with my data" hint="Off by default. Your reflections stay private.">
        <Toggle />
      </Row>
      <Row label="Export your data" hint="Download everything Ember remembers as a file.">
        <DangerButton onClick={handleExport} disabled={exporting}>
          {exporting ? "Exporting…" : "Export"}
        </DangerButton>
      </Row>
      <Row label="Import your data" hint="Restore from a previous export. Only adds — never replaces.">
        <input
          ref={importFileRef}
          type="file"
          accept="application/json"
          className="hidden"
          onChange={(e) => handleImport(e.target.files?.[0])}
        />
        <DangerButton onClick={() => importFileRef.current?.click()} disabled={importing}>
          {importing ? "Importing…" : "Import"}
        </DangerButton>
      </Row>
      <Row label="Clear all memory" hint={cleared ? "Cleared." : "Permanently forget every stored memory. This cannot be undone."}>
        <DangerButton onClick={handleClearMemory} disabled={clearing}>
          {clearing ? "Clearing…" : "Clear memory"}
        </DangerButton>
      </Row>
    </div>
  );
}

function BillingSection() {
  return (
    <div>
      <SectionTitle>Billing</SectionTitle>
      <div className="flex flex-col gap-4 rounded-xl border border-border-soft bg-surface p-5 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <p className="text-sm font-medium text-foreground">Ember Pro</p>
            <span className="rounded-full border border-accent/40 px-2 py-0.5 font-mono text-[10px] uppercase tracking-widest text-accent">Active</span>
          </div>
          <p className="mt-1 text-[13px] text-muted">Renews Jul 20, 2026</p>
        </div>
        <button
          disabled
          title="Coming soon"
          className="cursor-not-allowed rounded-lg border border-border-soft px-4 py-2 text-sm font-medium text-faint"
        >
          Manage plan
        </button>
      </div>

      <div className="h-8" />
      <SectionTitle>Payment method</SectionTitle>
      <Row label="Card on file" hint="No card added yet.">
        <button
          disabled
          title="Coming soon"
          className="cursor-not-allowed rounded-lg border border-border-soft px-4 py-2 text-sm font-medium text-faint"
        >
          Add card
        </button>
      </Row>

      <div className="h-8" />
      <SectionTitle>Invoices</SectionTitle>
      <div className="rounded-xl border border-border-soft bg-surface p-8 text-center text-[13px] text-faint">
        No invoices yet.
      </div>
    </div>
  );
}

function CapabilitiesSection() {
  const caps = [
    { label: "Web search", hint: "Let Ember look things up when it helps.", on: true },
    { label: "Code execution", hint: "Run Python snippets in a sandbox.", on: true },
    { label: "File uploads", hint: "Attach PDFs, spreadsheets, and images.", on: true },
    { label: "Memory & the Garden", hint: "Keep, consolidate, and let go of memories.", on: true },
    { label: "PDF export", hint: "Download a conversation as a PDF.", on: false },
  ];
  return (
    <div>
      <SectionTitle>Capabilities</SectionTitle>
      {caps.map((c) => (
        <Row key={c.label} label={c.label} hint={c.hint}>
          <Toggle defaultOn={c.on} />
        </Row>
      ))}
    </div>
  );
}

type McpClient = { key: string; name: string; where: string; snippet: (url: string, key: string) => string };

const MCP_CLIENTS: McpClient[] = [
  {
    key: "claude-code",
    name: "Claude Code",
    where: "Run in a terminal:",
    snippet: (url, key) => `claude mcp add --transport http ember ${url} --header "Authorization: Bearer ${key}"`,
  },
  {
    key: "cursor",
    name: "Cursor",
    where: "Add to ~/.cursor/mcp.json:",
    snippet: (url, key) =>
      JSON.stringify({ mcpServers: { ember: { url, headers: { Authorization: `Bearer ${key}` } } } }, null, 2),
  },
  {
    key: "vscode",
    name: "VS Code",
    where: "Add to .vscode/mcp.json, or your user MCP settings:",
    snippet: (url, key) =>
      JSON.stringify(
        { servers: { ember: { type: "http", url, headers: { Authorization: `Bearer ${key}` } } } },
        null,
        2
      ),
  },
  {
    key: "claude-desktop",
    name: "Claude Desktop",
    where: "Add to claude_desktop_config.json (needs Node.js), then restart Claude:",
    snippet: (url, key) =>
      JSON.stringify(
        {
          mcpServers: {
            ember: {
              command: "npx",
              args: ["-y", "mcp-remote", url, "--header", "Authorization:${EMBER_AUTH}"],
              env: { EMBER_AUTH: `Bearer ${key}` },
            },
          },
        },
        null,
        2
      ),
  },
];

function CopyBox({ text, onError }: { text: string; onError: (m: string) => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="relative rounded-lg border border-border-soft bg-raised">
      <pre className="overflow-x-auto whitespace-pre-wrap break-all p-3 pr-20 font-mono text-[12px] leading-relaxed text-foreground">
        {text}
      </pre>
      <button
        type="button"
        onClick={() =>
          navigator.clipboard
            .writeText(text)
            .then(() => {
              setCopied(true);
              setTimeout(() => setCopied(false), 1500);
            })
            .catch(() => onError("Couldn't copy. Select the text and copy it."))
        }
        className="absolute right-2 top-2 rounded-md border border-border-soft bg-surface px-2.5 py-1 text-[12px] text-muted transition-colors hover:text-foreground"
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

function ConnectorsSection() {
  const [keys, setKeys] = useState<ApiKeyRecord[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [readOnly, setReadOnly] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [created, setCreated] = useState<NewMcpKey | null>(null);
  const [client, setClient] = useState(MCP_CLIENTS[0].key);

  useEffect(() => {
    getApiKeys()
      .then((all) => setKeys(all.filter((k) => k.scope === "mcp" || k.scope === "mcp_read")))
      .catch(() => setError("Couldn't load your connections."));
  }, []);

  const create = async () => {
    setBusy("create");
    setError(null);
    try {
      const made = await createMcpKey(name.trim(), readOnly);
      setCreated(made);
      setName("");
      setReadOnly(false);
      setKeys(await getApiKeys().then((all) => all.filter((k) => k.scope === "mcp" || k.scope === "mcp_read")));
    } catch (e) {
      setError(humanize(e, "Couldn't create the connection."));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (k: ApiKeyRecord) => {
    const ok = await confirmAction({
      title: `Remove ${k.label ?? "this connection"}?`,
      body: "It loses access to your memory at once.",
      confirmLabel: "Remove",
      danger: true,
    });
    if (!ok) return;
    setBusy(k.id);
    try {
      await revokeApiKey(k.id);
      setKeys((current) => (current ?? []).filter((x) => x.id !== k.id));
    } catch {
      setError("Couldn't remove that connection. Please try again.");
    } finally {
      setBusy(null);
    }
  };

  const chosen = MCP_CLIENTS.find((c) => c.key === client) ?? MCP_CLIENTS[0];

  return (
    <div>
      <SectionTitle>AI tools</SectionTitle>
      <p className="-mt-2 mb-2 text-[13px] leading-relaxed text-muted">
        Let Claude, Cursor, VS Code and other AI tools use what Ember remembers, through MCP. They can search your
        memory, look up people, commitments and your calendar, and save what you tell them, so every tool knows you
        the same way. Each connection has its own key that opens only your memory; remove it here to cut it off.
      </p>
      {error && <p className="mb-2 text-[13px] text-foreground">{error}</p>}

      {keys === null ? (
        !error && <p className="py-6 text-[13px] text-faint">Loading…</p>
      ) : (
        keys.map((k) => (
          <Row
            key={k.id}
            label={k.label ?? "Unnamed connection"}
            hint={
              <>
                {k.scope === "mcp_read" ? "Read only" : "Read and save"}
                {" · "}
                <span className="font-mono">{k.prefix}…</span>
                {k.last_used_at ? ` · last used ${fmtDeviceDate(k.last_used_at)}` : " · not used yet"}
              </>
            }
          >
            <DangerButton onClick={() => remove(k)} disabled={busy !== null}>
              {busy === k.id ? "Removing…" : "Remove"}
            </DangerButton>
          </Row>
        ))
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) create();
        }}
        className="border-b border-border-soft py-5"
      >
        <p className="text-sm font-medium text-foreground">Connect a tool</p>
        <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Name, like Cursor"
            maxLength={60}
            aria-label="Connection name"
            className="min-w-0 flex-1 rounded-lg border border-border-soft bg-raised px-3 py-2 text-sm text-foreground outline-none placeholder:text-faint focus:border-border"
          />
          <label className="flex items-center gap-2 px-1 text-[13px] text-muted">
            <Toggle checked={readOnly} onChange={setReadOnly} />
            Read only
          </label>
          <DangerButton disabled={busy !== null || !name.trim()}>{busy === "create" ? "Creating…" : "Create"}</DangerButton>
        </div>
        <p className="mt-2 text-[12px] text-faint">
          Read only connections can search and look things up, but can&apos;t save, correct or forget anything.
        </p>
      </form>

      {created && (
        <div className="mt-5 rounded-xl border border-border-soft bg-surface p-4">
          <p className="text-sm font-medium text-foreground">{created.label} is ready</p>
          <p className="mt-1 text-[13px] text-muted">
            Copy the setup for your tool now. For your safety Ember can&apos;t show this key again; if you lose it,
            remove the connection and make a new one.
          </p>
          <div className="mt-4 flex flex-wrap gap-1.5" role="tablist">
            {MCP_CLIENTS.map((c) => (
              <button
                key={c.key}
                type="button"
                role="tab"
                aria-selected={c.key === client}
                onClick={() => setClient(c.key)}
                className={`rounded-lg px-3 py-1.5 text-[13px] transition-colors ${
                  c.key === client ? "bg-raised font-medium text-foreground" : "text-muted hover:text-foreground"
                }`}
              >
                {c.name}
              </button>
            ))}
          </div>
          <p className="mb-2 mt-3 text-[13px] text-muted">{chosen.where}</p>
          <CopyBox text={chosen.snippet(created.url, created.key)} onError={setError} />
          <details className="mt-3 text-[13px] text-muted">
            <summary className="cursor-pointer text-faint hover:text-foreground">Another tool</summary>
            <p className="mb-2 mt-2">
              Any MCP client that supports HTTP servers works. Give it this address, with the key as a bearer token in
              the Authorization header.
            </p>
            <CopyBox text={created.url} onError={setError} />
            <div className="mt-2">
              <CopyBox text={created.key} onError={setError} />
            </div>
          </details>
          <div className="mt-4">
            <DangerButton onClick={() => setCreated(null)}>Done</DangerButton>
          </div>
        </div>
      )}

      <div className="mt-10">
        <SectionTitle>Other connectors</SectionTitle>
        <p className="-mt-2 mb-5 text-[13px] text-muted">Connect Ember to the tools where your life already lives.</p>
        <div className="rounded-xl border border-border-soft bg-surface p-8 text-center">
          <p className="text-[13px] text-faint">No connectors yet.</p>
          <Link
            href="/flower/dashboard"
            className="mt-4 inline-block rounded-lg bg-foreground px-4 py-2 text-sm font-medium text-void transition-transform hover:scale-[1.03]"
          >
            Add connector
          </Link>
        </div>
      </div>
    </div>
  );
}

const SECTIONS: Record<SectionKey, () => ReactNode> = {
  general: GeneralSection,
  reminders: RemindersSection,
  whatsapp: WhatsAppSection,
  calendar: CalendarSection,
  account: AccountSection,
  privacy: PrivacySection,
  billing: BillingSection,
  usage: UsageSection,
  capabilities: CapabilitiesSection,
  connectors: ConnectorsSection,
};

/* --- Page ----------------------------------------------------------------- */

export default function SettingsPage() {
  const [active, setActive] = useState<SectionKey>("general");
  const [query, setQuery] = useState("");
  const [mobileOpen, setMobileOpen] = useState(false); // mobile: showing a section's detail

  // /settings#reminders (the notification panel links here) opens that section.
  useEffect(() => {
    const fromHash = () => {
      const key = window.location.hash.slice(1) as SectionKey;
      if (key in SECTIONS) {
        setActive(key);
        setMobileOpen(true);
      }
    };
    Promise.resolve().then(fromHash);
    window.addEventListener("hashchange", fromHash);
    return () => window.removeEventListener("hashchange", fromHash);
  }, []);

  const filtered = useMemo(
    () => NAV.filter((n) => n.label.toLowerCase().includes(query.trim().toLowerCase())),
    [query]
  );

  const ActiveSection = SECTIONS[active];
  const activeLabel = NAV.find((n) => n.key === active)?.label ?? "";

  return (
    <div className="fixed inset-0 z-50 flex bg-background text-foreground">
      {/* Left rail */}
      <aside
        className={`${mobileOpen ? "hidden" : "flex"} w-full flex-col border-r border-border-soft bg-surface md:flex md:w-64 lg:w-72`}
      >
        <div className="p-4">
          <label className="flex items-center gap-2 rounded-lg border border-border-soft bg-raised px-3 py-2 text-muted focus-within:border-border">
            <Icon.search />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search"
              className="w-full bg-transparent text-sm text-foreground outline-none placeholder:text-faint"
            />
          </label>
        </div>
        <p className="px-6 pb-2 font-mono text-[10px] uppercase tracking-[0.2em] text-faint">Settings</p>
        <nav className="flex-1 overflow-y-auto px-3 pb-4" data-lenis-prevent>
          {filtered.map(({ key, label, Icon: I }) => {
            const isActive = key === active;
            return (
              <button
                key={key}
                onClick={() => {
                  setActive(key);
                  setMobileOpen(true);
                }}
                className={`mb-0.5 flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-sm transition-colors ${
                  isActive ? "bg-raised font-medium text-foreground" : "text-muted hover:bg-raised/60 hover:text-foreground"
                }`}
              >
                <I className={isActive ? "text-foreground" : "text-faint"} />
                {label}
              </button>
            );
          })}
          {filtered.length === 0 && (
            <p className="px-3 py-2 text-[13px] text-faint">No settings match “{query}”.</p>
          )}
        </nav>
        {/* Close (desktop) */}
        <div className="hidden border-t border-border-soft p-3 md:block">
          <Link
            href="/reflect"
            className="flex items-center gap-2 rounded-lg px-3 py-2 text-sm text-muted transition-colors hover:bg-raised/60 hover:text-foreground"
          >
            <Icon.back /> Back to Ember
          </Link>
        </div>
      </aside>

      {/* Content */}
      <main className={`${mobileOpen ? "flex" : "hidden"} min-w-0 flex-1 flex-col md:flex`}>
        {/* Header */}
        <div className="flex items-center justify-between gap-3 border-b border-border-soft px-4 py-3 sm:px-8">
          <button
            onClick={() => setMobileOpen(false)}
            className="flex items-center gap-1.5 text-sm text-muted transition-colors hover:text-foreground md:hidden"
          >
            <Icon.back /> {activeLabel}
          </button>
          <span className="hidden font-display text-sm font-medium text-foreground md:block">{activeLabel}</span>
          <Link
            href="/reflect"
            aria-label="Close settings"
            className="grid h-9 w-9 place-items-center rounded-full border border-border-soft text-muted transition-colors hover:text-foreground"
          >
            <Icon.close />
          </Link>
        </div>

        {/* Scroll area */}
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-6 sm:px-8 sm:py-8" data-lenis-prevent>
          <div className="mx-auto max-w-2xl pb-16">
            <ActiveSection />
          </div>
        </div>
      </main>
    </div>
  );
}
