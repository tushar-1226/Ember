import Link from "next/link";

/**
 * The page Ember shows instead of a crash or a missing page: what happened in
 * plain words and a way on, never a stack trace.
 */
export function EmberFault({
  label,
  title,
  body,
  onRetry,
}: {
  label: string;
  title: string;
  body: string;
  onRetry?: () => void;
}) {
  return (
    <main className="flex min-h-[70vh] w-full items-center justify-center px-6 py-20">
      <div className="w-full max-w-md text-center">
        <span className="mx-auto mb-6 block h-2 w-2 rounded-full bg-accent" aria-hidden />
        <p className="font-mono text-[10px] uppercase tracking-widest text-faint">{label}</p>
        <h1 className="mt-3 font-display text-3xl font-medium tracking-tight text-foreground">{title}</h1>
        <p className="mt-3 text-sm leading-relaxed text-muted">{body}</p>
        <div className="mt-8 flex items-center justify-center gap-2">
          {onRetry && (
            <button
              type="button"
              onClick={onRetry}
              className="rounded-lg bg-foreground px-4 py-2 text-sm font-medium text-void transition-opacity hover:opacity-90"
            >
              Try again
            </button>
          )}
          <Link
            href="/today"
            className="rounded-lg border border-border px-4 py-2 text-sm text-muted transition-colors hover:bg-raised hover:text-foreground"
          >
            Go to Today
          </Link>
        </div>
      </div>
    </main>
  );
}
