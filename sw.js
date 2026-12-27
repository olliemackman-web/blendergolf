// Offline cache. Code and pages: network first, so pushes to GitHub Pages show up on the next launch.
// Models, textures and the three.js CDN: cache first, so the second launch loads instantly and works offline.
const CACHE = 'blendergolf-v1';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  const heavy = /\/assets\/(models|textures|holes|icons)\//.test(url.pathname) || url.host.includes('jsdelivr') || url.host.includes('gstatic');
  if (heavy) {
    e.respondWith(caches.open(CACHE).then(async (c) => {
      const hit = await c.match(req);
      if (hit) return hit;
      const res = await fetch(req);
      if (res.ok) c.put(req, res.clone());
      return res;
    }));
  } else if (url.origin === location.origin) {
    e.respondWith(fetch(req).then((res) => {
      const copy = res.clone();
      caches.open(CACHE).then((c) => c.put(req, copy));
      return res;
    }).catch(() => caches.match(req)));
  }
});
