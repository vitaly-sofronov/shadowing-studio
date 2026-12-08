const CACHE = 'ss-player-v1';
const SHELL = ['./', './player.html', './lessons.json', './manifest.webmanifest'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE)
    .then(c => Promise.all(SHELL.map(u => c.add(u).catch(() => {}))))
    .then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// Сначала сеть (свежие уроки), при сбое — копия из кэша.
self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  // Проверка версии и перезагрузка с ?check — всегда из сети, мимо кэша
  if (url.searchParams.has('check')) {
    e.respondWith(
      fetch(req, { cache: 'no-store' }).catch(() =>
        caches.match('./player.html').then(hit => hit || Response.error()))
    );
    return;
  }
  // Версионированные quiz/audio (?v=stamp): свежие из сети,
  // офлайн — из кэша без учёта ?v, чтобы не отдавать вместо mp3 страницу плеера
  if (url.searchParams.has('v')) {
    e.respondWith(
      fetch(req, { cache: 'no-store' }).catch(() =>
        caches.match(req, { ignoreSearch: true }).then(hit => hit || Response.error()))
    );
    return;
  }
  e.respondWith(
    fetch(req).then(r => {
      const copy = r.clone();
      caches.open(CACHE).then(c => c.put(req, copy)).catch(() => {});
      return r;
    }).catch(() => caches.match(req).then(hit => hit || caches.match('./player.html')))
  );
});
