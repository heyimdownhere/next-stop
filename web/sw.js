/* Next Stop service worker: the app opens with no signal, showing the last board.

   - The page (/ and /?kiosk): from the network, or the saved copy if the
     network is down or takes over NET_WAIT ms.
   - Versioned files (file?v=<hash>, vendor/<lib>@<stamp>/...): saved the first
     time and used from then on; an older version of the same file is dropped.
   - Train data (GET /api/...): from the network, saved as it arrives (the
     last MAX_API answers). With no network the saved answer is used, marked
     with an "x-saved-at" header so the app can say it's old.
   Everything else (map tiles, online map backgrounds, history exports,
   settings changes) goes straight to the network as before.

   Nothing leaves the phone: the saved copies live in this browser's storage. */
"use strict";

const SHELL = "nextstop-shell-v1";
const DATA = "nextstop-data-v1";
const NET_WAIT = 3000;   // ms before a slow network loses to the saved copy
const MAX_API = 40;
// Answers not worth keeping offline: large exports, history, per-device alert
// state (needs a header), finding your train (needs your location now).
const SKIP_API = /^\/api\/(?:.*\/)?(?:history|export|stop-alerts|find|docs)|^\/api\/map$/;
const ICONS = ["/favicon.svg", "/manifest.webmanifest", "/icon-192.png"];

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(SHELL);
    // The page and its icons; its scripts are saved as the page asks for them
    // (and the page sends the list of what it already loaded, see "message").
    await cache.addAll(["/", ...ICONS]).catch(() => {});
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const keep = new Set([SHELL, DATA]);
    for (const name of await caches.keys()) if (!keep.has(name)) await caches.delete(name);
    await self.clients.claim();
  })());
});

// "vendor/maplibre@abc123/x.mjs" and "app.js?v=abc" -> what stays the same between versions.
function unversioned(url) {
  const u = new URL(url);
  u.pathname = u.pathname.replace(/^\/vendor\/([A-Za-z0-9_-]+)@[0-9a-f]+\//, "/vendor/$1/");
  u.searchParams.delete("v");
  return u.pathname + u.search;
}
const isVersioned = (u) => u.searchParams.has("v") || /^\/vendor\/[A-Za-z0-9_-]+@[0-9a-f]+\//.test(u.pathname);

async function saveVersioned(request, response) {
  const cache = await caches.open(SHELL);
  const base = unversioned(request.url);
  for (const old of await cache.keys()) {
    if (old.url !== request.url && isVersioned(new URL(old.url)) && unversioned(old.url) === base) await cache.delete(old);
  }
  await cache.put(request, response);
}

async function versionedFile(request) {
  const hit = await caches.match(request, { cacheName: SHELL });
  if (hit) return hit;
  const response = await fetch(request);
  if (response.ok) await saveVersioned(request, response.clone());
  return response;
}

// The network, but no longer than NET_WAIT when there's a saved copy to fall back on.
function networkFirst(request, saved, onFresh) {
  return new Promise((resolve, reject) => {
    let done = false;
    const fallback = async (err) => {
      if (done) return;
      const copy = await saved();
      if (copy) { done = true; resolve(copy); } else if (err) { done = true; reject(err); }
    };
    const timer = setTimeout(() => fallback(null), NET_WAIT);
    fetch(request).then((response) => {
      clearTimeout(timer);
      if (response.ok) onFresh(response.clone());
      if (!done) { done = true; resolve(response); }
    }, (err) => { clearTimeout(timer); fallback(err); });
  });
}

async function page(request) {
  const cache = await caches.open(SHELL);
  return networkFirst(request, () => cache.match("/"),
    (response) => cache.put("/", response).catch(() => {}));
}

async function apiData(request) {
  const cache = await caches.open(DATA);
  const saved = async () => {
    const copy = await cache.match(request);
    if (!copy) return null;
    const headers = new Headers(copy.headers);
    headers.set("x-saved-at", copy.headers.get("x-saved-at-store") || "");
    return new Response(copy.body, { status: copy.status, statusText: copy.statusText, headers });
  };
  return networkFirst(request, saved, async (response) => {
    const headers = new Headers(response.headers);
    headers.set("x-saved-at-store", String(Date.now()));
    const body = await response.blob();
    await cache.delete(request);  // re-added last, so the oldest come first in keys()
    await cache.put(request, new Response(body, { status: response.status, statusText: response.statusText, headers }));
    const keys = await cache.keys();
    for (const old of keys.slice(0, Math.max(0, keys.length - MAX_API))) await cache.delete(old);
  });
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === "navigate" || url.pathname === "/" || url.pathname === "/index.html") {
    if (request.mode === "navigate" && url.pathname !== "/" && url.pathname !== "/index.html") return;  // /api/docs etc.
    event.respondWith(page(request));
  } else if (url.pathname.startsWith("/api/")) {
    if (!SKIP_API.test(url.pathname)) event.respondWith(apiData(request));
  } else if (isVersioned(url)) {
    event.respondWith(versionedFile(request));
  } else if (ICONS.includes(url.pathname)) {
    event.respondWith(fetch(request).catch(() => caches.match(request, { cacheName: SHELL })));
  }
});

// The page sends the files it loaded before this worker was in charge (the
// first visit), so they're saved for the next offline start too.
self.addEventListener("message", (event) => {
  const urls = event.data && event.data.type === "save" && Array.isArray(event.data.urls) ? event.data.urls : [];
  event.waitUntil(Promise.all(urls.slice(0, 50).map(async (raw) => {
    let url;
    try { url = new URL(raw, self.location.origin); } catch (e) { return; }
    if (url.origin !== self.location.origin || !isVersioned(url)) return;
    if (await caches.match(url.href, { cacheName: SHELL })) return;
    try {
      const response = await fetch(url.href);
      if (response.ok) await saveVersioned(new Request(url.href), response);
    } catch (e) { /* offline again; next time */ }
  })));
});
