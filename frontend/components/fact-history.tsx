"use client";

/**
 * The timeline behind one belief — every version, oldest first.
 *
 * Ember revises rather than overwrites, so a fact that changed still has its
 * earlier versions on record. This is where that becomes visible: not just what
 * Ember believes, but when it started believing it and what it thought before.
 */

import { useEffect, useState } from "react";
import { getFactHistory, type FactVersion } from "@/lib/api";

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

export function FactHistory({ factId }: { factId: string }) {
  const [versions, setVersions] = useState<FactVersion[] | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getFactHistory(factId)
      .then((v) => !cancelled && setVersions(v))
      .catch(() => !cancelled && setError(true));
    return () => {
      cancelled = true;
    };
  }, [factId]);

  if (error) {
    return (
      <p className="mt-4 font-mono text-[11px] text-faint">Couldn&apos;t load this history.</p>
    );
  }
  if (!versions) {
    return <p className="mt-4 font-mono text-[11px] text-faint">Looking back…</p>;
  }
  if (versions.length <= 1) {
    return (
      <p className="mt-4 font-mono text-[11px] text-faint">
        This has never changed — one version since {formatDate(versions[0]?.created_at ?? null)}.
      </p>
    );
  }

  return (
    <ol className="mt-4 space-y-2 border-l border-border-soft pl-4">
      {versions.map((v) => {
        const superseded = v.status === "superseded";
        return (
          <li key={v.id} className="relative">
            <span
              className={`absolute -left-[21px] top-[6px] h-1.5 w-1.5 rounded-full ${
                superseded ? "bg-border-soft" : "bg-ember-amber"
              }`}
            />
            <p
              className={`text-[13px] leading-snug ${
                superseded ? "text-faint line-through" : "text-foreground"
              }`}
            >
              {v.fact}
            </p>
            <p className="font-mono text-[10px] uppercase tracking-[0.2em] text-faint">
              {formatDate(v.created_at)}
              {superseded && v.superseded_at ? ` – ${formatDate(v.superseded_at)}` : ""}
              {superseded ? "" : " · current"}
            </p>
          </li>
        );
      })}
    </ol>
  );
}
