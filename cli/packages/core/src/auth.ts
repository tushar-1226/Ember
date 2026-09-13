/**
 * The client half of `ember login`.
 *
 * A terminal can't receive a redirect and shouldn't be collecting passwords, so
 * it asks the server to start a device request, points the user at a browser
 * they're already signed into, and waits. See backend/agent/credentials.py.
 */

import * as os from "node:os";

export type DeviceLogin = {
  device_code: string;
  user_code: string;
  verification_url: string;
  verification_url_complete: string;
  expires_in: number;
  interval: number;
};

export class LoginError extends Error {}

/** A name for this machine, so the approval screen can say what's asking. */
export function defaultLabel(): string {
  return `ember-cli on ${os.hostname()}`;
}

export async function startDeviceLogin(apiUrl: string, label = defaultLabel()): Promise<DeviceLogin> {
  const response = await fetch(`${apiUrl}/auth/cli/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ label }),
  }).catch((e: Error) => {
    throw new LoginError(`Couldn't reach Ember at ${apiUrl} (${e.message}).`);
  });

  if (!response.ok) {
    throw new LoginError(`Couldn't start sign-in (HTTP ${response.status}).`);
  }
  return (await response.json()) as DeviceLogin;
}

export type PollOutcome =
  | { status: "approved"; api_key: string; user_id: string }
  | { status: "pending" | "slow_down" | "denied" | "expired" | "unknown" };

export async function pollOnce(apiUrl: string, deviceCode: string): Promise<PollOutcome> {
  const response = await fetch(`${apiUrl}/auth/cli/poll`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ device_code: deviceCode }),
  });
  if (!response.ok) throw new LoginError(`Sign-in failed (HTTP ${response.status}).`);
  return (await response.json()) as PollOutcome;
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Wait for the user to confirm in their browser. Honors the interval the server
 * advertises and backs off when told to — a client that hammers the endpoint
 * gets rate-limited, which only makes its own login slower.
 */
export async function waitForApproval(
  apiUrl: string,
  login: DeviceLogin,
  options: { signal?: AbortSignal; onTick?: (secondsLeft: number) => void } = {},
): Promise<{ apiKey: string; userId: string }> {
  const deadline = Date.now() + login.expires_in * 1000;
  let interval = Math.max(1, login.interval) * 1000;

  while (Date.now() < deadline) {
    if (options.signal?.aborted) throw new LoginError("Sign-in cancelled.");
    await sleep(interval);
    options.onTick?.(Math.max(0, Math.round((deadline - Date.now()) / 1000)));

    const outcome = await pollOnce(apiUrl, login.device_code);
    switch (outcome.status) {
      case "approved":
        return { apiKey: outcome.api_key, userId: outcome.user_id };
      case "pending":
        break;
      case "slow_down":
        interval += 1000;
        break;
      case "denied":
        throw new LoginError("That sign-in was denied in the browser.");
      case "expired":
      case "unknown":
        throw new LoginError("That sign-in request expired. Run `ember login` again.");
    }
  }
  throw new LoginError("That sign-in request expired. Run `ember login` again.");
}
