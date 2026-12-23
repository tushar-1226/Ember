"use client";

import { Sidebar } from "@/components/sidebar";

/** A signed-in page: the app rail on the left, a scrolling column on the right. */
export function AppPage({
  eyebrow,
  title,
  actions,
  children,
  width = "max-w-4xl",
}: {
  eyebrow?: string;
  title: React.ReactNode;
  actions?: React.ReactNode;
  children: React.ReactNode;
  width?: string;
}) {
  return (
    <div className="h-[100dvh] overflow-hidden bg-background">
      <Sidebar />
      <main className="h-[100dvh] w-full overflow-y-auto md:pl-64" data-lenis-prevent>
        <div className={`mx-auto w-full ${width} px-6 pb-24 pt-16 md:pt-10`}>
          <div className="flex flex-wrap items-end justify-between gap-4">
            <div>
              {eyebrow && <p className="font-mono text-[11px] uppercase tracking-[0.25em] text-faint">{eyebrow}</p>}
              <h1 className="mt-3 font-display text-3xl font-semibold tracking-tight text-foreground sm:text-4xl">{title}</h1>
            </div>
            {actions}
          </div>
          <div className="pt-8">{children}</div>
        </div>
      </main>
    </div>
  );
}
