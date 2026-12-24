/**
 * Browser notifications for reminders (Web Push), and the user's time zone.
 *
 * Turning them on registers /sw.js, asks the browser's permission, subscribes
 * with the server's public key and hands the subscription to the backend.
 * Everything here is per device: each browser is turned on separately.
 */

import {
  getPushKey,
  removePushSubscription,
  savePushSubscription,
  updateReminderSettings,
  type ReminderSettings,
} from "@/lib/api";

export type PushState = "unsupported" | "denied" | "off" | "on";

export function pushSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    window.isSecureContext &&
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window
  );
}

async function registration(): Promise<ServiceWorkerRegistration> {
  const existing = await navigator.serviceWorker.getRegistration("/");
  return existing ?? navigator.serviceWorker.register("/sw.js", { scope: "/" });
}

/** This device's subscription, if it has one. */
export async function currentSubscription(): Promise<PushSubscription | null> {
  if (!pushSupported()) return null;
  const reg = await navigator.serviceWorker.getRegistration("/");
  return reg ? reg.pushManager.getSubscription() : null;
}

export async function pushState(): Promise<PushState> {
  if (!pushSupported()) return "unsupported";
  if (Notification.permission === "denied") return "denied";
  return (await currentSubscription()) ? "on" : "off";
}

function keyBytes(base64url: string): Uint8Array<ArrayBuffer> {
  const pad = "=".repeat((4 - (base64url.length % 4)) % 4);
  const raw = atob((base64url + pad).replace(/-/g, "+").replace(/_/g, "/"));
  const out = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

/** "Chrome on Linux": enough to tell devices apart in Settings. */
function deviceLabel(): string {
  const ua = navigator.userAgent;
  const browser = /Edg\//.test(ua)
    ? "Edge"
    : /Firefox\//.test(ua)
      ? "Firefox"
      : /Chrome\//.test(ua)
        ? "Chrome"
        : /Safari\//.test(ua)
          ? "Safari"
          : "Browser";
  const os = /Android/.test(ua)
    ? "Android"
    : /iPhone|iPad/.test(ua)
      ? "iOS"
      : /Mac OS X/.test(ua)
        ? "macOS"
        : /Windows/.test(ua)
          ? "Windows"
          : /Linux/.test(ua)
            ? "Linux"
            : "";
  return os ? `${browser} on ${os}` : browser;
}

/** Ask permission and subscribe this device. Throws a message fit to show. */
export async function enablePush(): Promise<ReminderSettings> {
  if (!pushSupported()) throw new Error("This browser can't receive notifications.");
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    throw new Error(
      permission === "denied"
        ? "Notifications are blocked for this site. Allow them in the browser's site settings, then try again."
        : "Notifications weren't allowed.",
    );
  }
  const { public_key } = await getPushKey();
  if (!public_key) throw new Error("The server can't send notifications right now.");
  const reg = await registration();
  await navigator.serviceWorker.ready;
  let sub = await reg.pushManager.getSubscription();
  // A subscription made with another key (the server's key changed) can't be used.
  if (sub) {
    const current = sub.options.applicationServerKey;
    const wanted = keyBytes(public_key);
    const same =
      current && new Uint8Array(current).length === wanted.length && new Uint8Array(current).every((b, i) => b === wanted[i]);
    if (!same) {
      await sub.unsubscribe();
      sub = null;
    }
  }
  if (!sub) {
    try {
      sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(public_key) });
    } catch {
      // Chrome says "Registration failed - permission denied" when it can't
      // reach its push service, not only when permission was refused.
      throw new Error(
        "This browser couldn't sign up for notifications. Its push service may be blocked or unavailable; reminders still show in the bell.",
      );
    }
  }
  const json = sub.toJSON();
  if (!json.endpoint || !json.keys?.p256dh || !json.keys?.auth) throw new Error("The browser gave an incomplete subscription.");
  return savePushSubscription({
    endpoint: json.endpoint,
    keys: { p256dh: json.keys.p256dh, auth: json.keys.auth },
    label: deviceLabel(),
  });
}

/** Unsubscribe this device. Returns the new settings, or null if it had none. */
export async function disablePush(): Promise<ReminderSettings | null> {
  const sub = await currentSubscription();
  if (!sub) return null;
  const endpoint = sub.endpoint;
  await sub.unsubscribe().catch(() => {});
  return removePushSubscription(endpoint);
}

export function browserTimeZone(): string | null {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
}

/** Tell the server the user's time zone, once per zone per account in this
 * browser. `account` only keys the local note of what was sent. */
export async function syncTimeZone(account: string): Promise<void> {
  const tz = browserTimeZone();
  if (!tz) return;
  const key = `ember:tz-sent:${account}`;
  if (localStorage.getItem(key) === tz) return;
  await updateReminderSettings({ timezone: tz });
  localStorage.setItem(key, tz);
}

/** This device turned notifications on or off: the app's listeners re-check. */
export const PUSH_CHANGED = "ember:push-changed";
export function notifyPushChanged() {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(PUSH_CHANGED));
}
