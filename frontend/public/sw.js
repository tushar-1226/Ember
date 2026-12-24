/*
 * Ember's service worker. It does one thing: show the reminders the server
 * pushes (agent/push.py), and open Ember on the right page when one is
 * clicked. No caching, no offline pages, so it can never serve a stale app.
 */

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { title: "Ember", body: event.data ? event.data.text() : "" };
  }
  const title = data.title || "Ember";
  event.waitUntil(
    self.registration.showNotification(title, {
      body: data.body || "",
      icon: "/icon.png",
      badge: "/icon.png",
      // One notification per commitment: a newer reminder replaces an older one.
      tag: data.tag || data.id || undefined,
      data: { url: data.url || "/commitments", id: data.id || null },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const path = (event.notification.data && event.notification.data.url) || "/commitments";
  // Only ever open a page of this site, whatever the payload says.
  let target = new URL("/commitments", self.location.origin).href;
  try {
    const u = new URL(path, self.location.origin);
    if (u.origin === self.location.origin) target = u.href; // "//elsewhere.com" resolves off-site
  } catch {}
  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const client of windows) {
        if (new URL(client.url).origin === self.location.origin && "focus" in client) {
          await client.focus();
          if ("navigate" in client) await client.navigate(target).catch(() => {});
          return;
        }
      }
      await self.clients.openWindow(target);
    })(),
  );
});
