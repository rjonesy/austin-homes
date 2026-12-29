const PHOTO_CACHE = 'austin-homes-photos-v1';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== PHOTO_CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});
self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  // Only runtime-cache full-res listing photos; NEVER cache HTML or data.json so refreshes stay live
  if (url.pathname.includes('/photos/') && /\.(webp|jpe?g|png)$/i.test(url.pathname)) {
    e.respondWith(
      caches.open(PHOTO_CACHE).then(cache =>
        cache.match(req).then(hit => hit || fetch(req).then(res => {
          if (res && res.ok) cache.put(req, res.clone());
          return res;
        }))
      )
    );
  }
});
