"use client";

import { Sidebar } from "@/components/sidebar";

/** The integrations dashboard is an app surface: same rail as the rest of the app. */
export default function FlowerDashboardLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="h-[100dvh] overflow-hidden bg-background">
      <Sidebar />
      <div className="h-[100dvh] w-full overflow-y-auto md:pl-64" data-lenis-prevent>
        {children}
      </div>
    </div>
  );
}
