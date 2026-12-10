/* Next Stop service worker: opens with no signal and shows the last board, marked as old.
 *
 * - The page (index.html) comes from the network first, and from the cache only when
 *   the network fails. Its scripts and styles have versioned addresses (?v=<hash>), so
 *   a cached copy of one is never out of date: those come from the cache first.
 * - A few GET /api answers (the board, stations, lines, status, alerts) are kept, the
 *   last one of each, for when the network fails; such an answer carries the header
 *   X-SW-Cached-At (ms) so the page can say "Offline, last updated …".
 * - Only plain 200 answers from this server are kept: never a redirect (Cloudflare Access
 *   sends one when a sign-in runs out; it goes back to the page untouched), never
 *   anything else from another site, never a POST, never sign-in or account pages.
 * - The page registers sw.js?shell=<version>: a new version installs a new worker,
 *   which takes over at once and drops the old caches.
 */
"use strict";

// Not "?v=": the server would mark that address as cacheable for a year.
const VERSION = new URL(self.location.href).searchParams.get("shell") || "0";
const SHELL = `next-stop-shell-${VERSION}`;
const DATA = "next-stop-data-v1";
// Answers worth having offline (exact paths). /api/settings is the commute (station ids),
// needed to open on the same board; /api/me (the account) is never kept. Signing out
// (/cdn-cgi/access/logout) drops them all.
const DATA_PATHS = new Set([
  "/api/status", "/api/settings", "/api/stations", "/api/lines", "/api/alerts",
  "/api/departures", "/api/timetable", "/api/line", "/api/destinations",
]);
const DATA_MAX = 40;

const scope = new URL(self.registration.scope);
const PAGE = new URL("./", scope).href;
const keepable = (res) => !!res && res.status === 200 && res.type === "basic" && !res.redirected;
const never = (url) => url.pathname.startsWith("/cdn-cgi/") || url.pathname.startsWith("/auth");

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(SHELL);
    // The page, and the files it links (not the map library: big, and loaded only when needed).
    const res = await fetch(PAGE, { cache: "no-store", redirect: "manual" });
    if (keepable(res)) {
      const html = await res.clone().text();
      await cache.put(PAGE, res);
      const urls = new Set();
      for (const m of html.matchAll(/(?:src|href)="([^"#]+)"/g)) {
        const u = new URL(m[1], PAGE);
        if (u.origin === scope.origin && !u.pathname.includes("/vendor/") && !never(u)
            && /\.(?:js|css|png|svg|webmanifest)$/.test(u.pathname)) urls.add(u.href);
      }
      await Promise.all([...urls].map(async (u) => {
        try {
          const r = await fetch(u, { redirect: "manual" });
          if (keepable(r)) await cache.put(u, r);
        } catch (e) { /* the page fetches it itself later */ }
      }));
    }
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith("next-stop-shell-") && name !== SHELL) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== scope.origin || never(url)) {
    // Signing out: forget the kept answers too.
    if (url.origin === scope.origin && url.pathname === "/cdn-cgi/access/logout") caches.delete(DATA);
    return;
  }
  if (req.mode === "navigate") {
    if (url.pathname === new URL(PAGE).pathname || url.pathname === "/index.html") event.respondWith(page(req));
    return;
  }
  if (DATA_PATHS.has(url.pathname)) { event.respondWith(data(req)); return; }
  if (url.searchParams.has("v") || /\/vendor\/[^/]+@[0-9a-f]+\//.test(url.pathname)
      || /\.(?:png|svg|webmanifest)$/.test(url.pathname)) {
    event.respondWith(asset(req));
  }
});

// The page: network first (a redirect, e.g. to sign in, goes through as it is).
async function page(req) {
  try {
    const res = await fetch(req);
    if (keepable(res)) {
      const copy = res.clone();
      caches.open(SHELL).then((c) => c.put(PAGE, copy));
    }
    return res;
  } catch (e) {
    const hit = await caches.match(PAGE);
    if (hit) return hit;
    throw e;
  }
}

// Versioned files: cache first. Icons and the manifest: cache, refreshed in the background.
async function asset(req) {
  const hit = await caches.match(req);
  const fresh = fetch(req).then(async (res) => {
    if (keepable(res)) await (await caches.open(SHELL)).put(req, res.clone());
    return res;
  });
  if (hit) { fresh.catch(() => {}); return hit; }
  return fresh;
}

// Data: network first; the last good answer when the network fails.
async function data(req) {
  let res;
  try {
    res = await fetch(new Request(req, { redirect: "manual" }));
  } catch (e) {
    const cache = await caches.open(DATA);
    const hit = await cache.match(req);
    if (!hit) throw e;
    return hit;
  }
  if (keepable(res)) {
    const copy = res.clone();
    (async () => {
      const cache = await caches.open(DATA);
      const headers = new Headers(copy.headers);
      headers.set("X-SW-Cached-At", String(Date.now()));
      await cache.put(req, new Response(await copy.blob(), { status: 200, headers }));
      const keys = await cache.keys();
      for (const k of keys.slice(0, Math.max(0, keys.length - DATA_MAX))) await cache.delete(k);
    })();
  }
  return res;
}
