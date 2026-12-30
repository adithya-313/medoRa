/**
 * Keeps the files of the app on the phone. NEVER answers of the API: they would show old numbers as new ones, and could contain names.
 *
 *     install    loads all files of this version. If one fails, the old version stays
 *     activate   forgets older versions
 *     fetch      answers with the file on the phone; everything else goes to the internet untouched
 *
 * A new version is loaded while the old one is open, and is used from the next start on. FILES and VERSION are filled in by owner/vite.config.ts.
 */
const VERSION = "__VERSION__";
const FILES = __FILES__;
const NAME = `medora-owner-${VERSION}`;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(NAME).then((cache) => cache.addAll(FILES)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => Promise.all(names.filter((name) => name.startsWith("medora-owner-") && name !== NAME).map((name) => caches.delete(name))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const address = new URL(request.url);
  const base = new URL(self.registration.scope).pathname;
  if (request.method !== "GET" || address.origin !== self.location.origin || !address.pathname.startsWith(base)) {
    return;
  }
  // Every page of the app is the same file. The part behind "?" is the answer of the login page and must not be stored.
  const wanted = request.mode === "navigate" ? base : request;
  event.respondWith(caches.open(NAME).then((cache) => cache.match(wanted)).then((found) => found ?? fetch(request)));
});
