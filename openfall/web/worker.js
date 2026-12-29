'use strict';

// Keeps a copy of the phone page on the phone. The computer gets a new address at every
// start, so this page still has to open at an old one, to look for the new one from there.
const FILES = ['/', '/web/phone.css', '/web/phone.js', '/web/common.js', '/web/assistant.js', '/web/icon.png'];
const WAIT_MS = 4000;

self.oninstall = event => {
  self.skipWaiting();
  event.waitUntil(caches.open('page').then(cache => cache.addAll(FILES)));
};
self.onactivate = event => event.waitUntil(self.clients.claim());

async function answer(path) {
  const cache = await caches.open('page');
  const copy = await cache.match(path);
  // The page writes this when the computer has left. Whatever answers here now is not ours.
  if (copy && await cache.match('/moved')) return copy;
  try {
    const response = await fetch(path, copy ? {signal: AbortSignal.timeout(WAIT_MS)} : {});
    if (!response.ok) return copy ?? response;
    await cache.put(path, response.clone());
    return response;
  } catch (error) {
    if (copy) return copy;
    throw error;
  }
}

self.onfetch = event => {
  const url = new URL(event.request.url);
  const isOurs = event.request.method === 'GET' && url.origin === location.origin;
  const isPart = FILES.includes(url.pathname) || /^\/web\/words-\w+\.json$/.test(url.pathname);
  if (isOurs && isPart) event.respondWith(answer(url.pathname));
};
