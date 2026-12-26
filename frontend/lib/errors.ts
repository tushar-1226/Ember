/**
 * Ember's errors, in words a person can act on.
 *
 * Every failed request ends up here: a network failure ("Failed to fetch"), a
 * status code, or the backend's own `detail`. The backend's detail is shown
 * when it reads like a sentence for people; anything that reads like a
 * developer message (a field name, a status code, a stack trace) is replaced
 * with a plain one chosen by status.
 */

export class EmberError extends Error {
  readonly status: number | null;

  constructor(message: string, status: number | null = null) {
    super(message);
    this.name = "EmberError";
    this.status = status;
  }
}

export const OFFLINE_MESSAGE =
  "Ember can't reach its server right now. Check your connection and try again in a moment.";

export const GENERIC_MESSAGE = "Something went wrong on Ember's side. Try again in a moment.";

const BY_STATUS: Record<number, string> = {
  400: "Ember couldn't understand that. Check it and try again.",
  401: "Your session ended. Sign in again to continue.",
  403: "You don't have access to that.",
  404: "That isn't here any more. It may have been deleted.",
  409: "That clashes with something you already have.",
  413: "That's too large for Ember to take.",
  422: "Ember couldn't understand that. Check it and try again.",
  429: "That's a lot at once. Wait a minute and try again.",
};

function byStatus(status: number): string {
  if (BY_STATUS[status]) return BY_STATUS[status];
  if (status >= 500) return GENERIC_MESSAGE;
  return "That didn't work. Try again.";
}

/** True for text written for a developer, not for the person using Ember. */
export function looksTechnical(text: string): boolean {
  const t = text.trim();
  if (!t || t.length > 240) return true;
  return (
    /\b(GET|POST|PUT|PATCH|DELETE)\s+\//.test(t) || // "POST /loops failed: 500"
    /\bfailed:?\s*\d{3}\b/i.test(t) ||
    /\(\d{3}\)/.test(t) || // "Couldn't complete that (500)."
    /\b[a-z]+_[a-z_]+\b/.test(t) || // field names: due_at, expires_at
    /\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b/.test(t) || // env names: SPOTIFY_CLIENT_ID
    /\.env\b|traceback|exception|undefined|null\b|NaN|ISO ?8601|YYYY|must be one of|unexpected token|JSON|fetch|NetworkError|Load failed|TypeError|SyntaxError/i.test(
      t,
    ) ||
    /^(Not found|Not JSON|Too large|Bad signature|Verification failed|Authentication failed)\.?$/i.test(t) ||
    /^[\[{]/.test(t)
  );
}

/** True when the request never reached the server (offline, server down, CORS). */
export function isNetworkError(e: unknown): boolean {
  if (e instanceof EmberError) return e.status === null && e.message === OFFLINE_MESSAGE;
  if (!(e instanceof Error)) return false;
  return e.name === "TypeError" && /fetch|network|load failed/i.test(e.message);
}

export function isAbort(e: unknown): boolean {
  return e instanceof Error && e.name === "AbortError";
}

/** The error to throw when fetch itself failed. */
export function networkError(): EmberError {
  return new EmberError(OFFLINE_MESSAGE);
}

/** Read the backend's `detail` off a failed response and turn it into an EmberError. */
export async function errorFromResponse(res: Response, fallback?: string): Promise<EmberError> {
  let detail: unknown = null;
  try {
    const body = await res.clone().json();
    detail = body?.detail ?? null;
  } catch {
    detail = null;
  }
  if (typeof detail === "string" && !looksTechnical(detail)) return new EmberError(detail, res.status);
  // A status that says more than any fallback could keep its own wording.
  if (res.status === 401 || res.status === 429 || res.status >= 500 || !fallback) {
    return new EmberError(byStatus(res.status), res.status);
  }
  return new EmberError(fallback, res.status);
}

/**
 * A message to show for anything a `catch` received. `fallback` names what
 * failed ("Couldn't save that."), and is used when the error itself has
 * nothing better to say.
 */
export function humanize(e: unknown, fallback = "That didn't work. Try again."): string {
  if (isNetworkError(e)) return OFFLINE_MESSAGE;
  if (e instanceof EmberError) return e.message;
  if (e instanceof Error && !looksTechnical(e.message)) return e.message;
  if (typeof e === "string" && !looksTechnical(e)) return e;
  return fallback;
}
