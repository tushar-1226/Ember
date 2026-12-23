"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Sidebar } from "@/components/sidebar";

const TABS = [
  { label: "Facts", href: "/memory" },
  { label: "Changes", href: "/memory/changes" },
  { label: "Time travel", href: "/memory/time-travel" },
  { label: "Fading", href: "/memory/fading" },
  { label: "Graph", href: "/memory/graph" },
  { label: "Lab", href: "/memory/lab" },
];

/** The Memory section: everything Ember knows about the user, in one place. */
export default function MemoryLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() || "/memory";

  return (
    <div className="h-[100dvh] overflow-hidden bg-background">
      <Sidebar />
      <main className="h-[100dvh] w-full overflow-y-auto md:pl-64" data-lenis-prevent>
        <div className="mx-auto w-full max-w-6xl px-6 pb-24 pt-16 md:pt-10">
          <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-faint">Memory</p>
          <h1 className="mt-3 font-display text-3xl font-semibold tracking-tight text-foreground sm:text-4xl">
            What Ember knows about you
          </h1>

          <nav aria-label="Memory sections" className="mt-6 flex gap-1 overflow-x-auto border-b border-border-soft">
            {TABS.map((t) => {
              const active = t.href === "/memory" ? pathname === "/memory" : pathname.startsWith(t.href);
              return (
                <Link
                  key={t.href}
                  href={t.href}
                  aria-current={active ? "page" : undefined}
                  className={`-mb-px shrink-0 border-b-2 px-3.5 py-2.5 text-[13px] transition-colors ${
                    active ? "border-foreground text-foreground" : "border-transparent text-muted hover:text-foreground"
                  }`}
                >
                  {t.label}
                </Link>
              );
            })}
          </nav>

          <div className="pt-8">{children}</div>
        </div>
      </main>
    </div>
  );
}
