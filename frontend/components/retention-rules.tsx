"use client";

/**
 * Per-category retention: "keep health memories for 90 days". The server
 * dates every memory in the category (agent/expiry.py), skips pinned ones and
 * any the user dated or kept by hand, and gives memories already past the
 * limit a grace period before they go, which the preview spells out.
 */

import { useState } from "react";
import { getRetentionPreview, type RetentionPreview } from "@/lib/api";

const DAY_OPTIONS = [
  { days: 7, label: "1 week" },
  { days: 30, label: "1 month" },
  { days: 90, label: "3 months" },
  { days: 180, label: "6 months" },
  { days: 365, label: "1 year" },
];

function daysLabel(days: number) {
  return DAY_OPTIONS.find((o) => o.days === days)?.label ?? `${days} days`;
}

export function RetentionRules({
  rules,
  categories,
  onSave,
}: {
  rules: Record<string, number>;
  categories: string[];
  onSave: (rules: Record<string, number>) => Promise<void>;
}) {
  const [category, setCategory] = useState("");
  const [days, setDays] = useState(90);
  const [preview, setPreview] = useState<(RetentionPreview & { category: string; days: number }) | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const entries = Object.entries(rules).sort(([a], [b]) => a.localeCompare(b));
  const suggestions = categories.filter((c) => !(c.toLowerCase() in rules));

  async function check(e: React.FormEvent) {
    e.preventDefault();
    const c = category.trim().toLowerCase();
    if (!c) return;
    setBusy(true);
    setError(null);
    try {
      setPreview({ ...(await getRetentionPreview(c, days)), category: c, days });
    } catch {
      setError("Couldn't check that rule. Try again.");
    } finally {
      setBusy(false);
    }
  }

  async function save(next: Record<string, number>) {
    setBusy(true);
    setError(null);
    try {
      await onSave(next);
      setPreview(null);
      setCategory("");
    } catch {
      setError("Couldn't save that. Try again.");
    } finally {
      setBusy(false);
    }
  }

  function remove(c: string) {
    const next = { ...rules };
    delete next[c];
    save(next);
  }

  const field =
    "rounded-xl border border-border-soft bg-void px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30";

  return (
    <div>
      {entries.length > 0 ? (
        <ul className="space-y-2">
          {entries.map(([c, d]) => (
            <li
              key={c}
              className="flex items-center justify-between gap-3 rounded-xl border border-border-soft px-4 py-2.5 text-[14px]"
            >
              <span className="text-foreground">
                {c} <span className="text-muted">kept for {daysLabel(d)}</span>
              </span>
              <button
                type="button"
                disabled={busy}
                onClick={() => remove(c)}
                aria-label={`Remove the rule for ${c}`}
                className="font-mono text-[11px] text-faint hover:text-foreground disabled:opacity-40"
              >
                remove
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-[13px] text-faint">No rules. Memories are kept until you forget them.</p>
      )}

      <form onSubmit={check} className="mt-4 flex flex-wrap gap-2">
        <input
          value={category}
          onChange={(e) => {
            setCategory(e.target.value);
            setPreview(null);
          }}
          list="retention-categories"
          placeholder="Category, e.g. health"
          aria-label="Category"
          maxLength={40}
          className={`${field} w-full max-w-xs`}
        />
        <datalist id="retention-categories">
          {suggestions.map((c) => (
            <option key={c} value={c} />
          ))}
        </datalist>
        <select
          value={days}
          onChange={(e) => {
            setDays(Number(e.target.value));
            setPreview(null);
          }}
          aria-label="Keep for"
          className={field}
        >
          {DAY_OPTIONS.map((o) => (
            <option key={o.days} value={o.days}>
              Keep for {o.label}
            </option>
          ))}
        </select>
        <button
          type="submit"
          disabled={!category.trim() || busy}
          className="shrink-0 rounded-xl bg-foreground px-4 py-2.5 text-[13px] font-medium text-void disabled:opacity-30"
        >
          Check
        </button>
      </form>

      {preview && (
        <div className="mt-4 rounded-xl border border-border bg-void p-4">
          <p className="text-[14px] text-foreground">
            {preview.covered === 0
              ? `No memories in "${preview.category}" yet. New ones will be forgotten ${daysLabel(preview.days)} after Ember learns them.`
              : `This covers ${preview.covered} ${preview.covered === 1 ? "memory" : "memories"} in "${preview.category}". Each is forgotten ${daysLabel(preview.days)} after Ember learned it.`}
          </p>
          {preview.overdue > 0 && (
            <p className="mt-2 text-[13px] text-foreground">
              {preview.overdue} {preview.overdue === 1 ? "is" : "are"} already older than that and will be forgotten in{" "}
              {preview.grace_hours} hours. You can still remove the rule before then.
            </p>
          )}
          <p className="mt-2 text-[12px] text-muted">Pinned memories, and ones you dated or kept yourself, are left alone.</p>
          <div className="mt-4 flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => save({ ...rules, [preview.category]: preview.days })}
              className="rounded-full bg-foreground px-3 py-1 text-[12px] font-medium text-void disabled:opacity-40"
            >
              Save rule
            </button>
            <button
              type="button"
              onClick={() => setPreview(null)}
              className="rounded-full border border-border-soft px-3 py-1 text-[12px] text-muted hover:text-foreground"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
      {error && (
        <p role="alert" className="mt-3 text-[13px] text-foreground">
          {error}
        </p>
      )}
    </div>
  );
}
