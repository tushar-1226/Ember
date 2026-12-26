"use client";

import { EmberFault } from "@/components/ember-fault";
import { isNetworkError } from "@/lib/errors";

/** A page that broke while showing: Ember's own words, and a way back. */
export default function Error({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  const offline = isNetworkError(error);
  return (
    <EmberFault
      label={offline ? "Can't reach Ember" : "Something broke"}
      title={offline ? "Ember is out of reach" : "This page stumbled"}
      body={
        offline
          ? "Ember can't reach its server right now. Check your connection, then try again."
          : "Something on this page didn't work. Nothing you saved is lost. Try again, or head back to Today."
      }
      onRetry={reset}
    />
  );
}
