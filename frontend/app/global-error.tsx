"use client";

import "./globals.css";
import { EmberFault } from "@/components/ember-fault";

/** When even the app's frame fails to load: the same calm page, on its own. */
export default function GlobalError({ reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <html lang="en" data-theme="dark">
      <body className="min-h-screen bg-background text-foreground antialiased">
        <EmberFault
          label="Something broke"
          title="Ember couldn't load"
          body="Something went wrong while opening Ember. Nothing you saved is lost. Try again in a moment."
          onRetry={reset}
        />
      </body>
    </html>
  );
}
