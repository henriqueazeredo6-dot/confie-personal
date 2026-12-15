const cachePrefix = 'confie-pwa-';
const cacheName = `${cachePrefix}1`;
const offlinePage = new URL('static/pwa-offline.html', self.location.href);

self.addEventListener('install', (event) => {
    // Guarde apenas a página pública de contingência. Os dados do usuário ficam na rede.
    const request = new Request(offlinePage, {
        credentials: 'omit',
        redirect: 'error',
        cache: 'reload',
    });
    event.waitUntil(caches.open(cacheName).then((cache) => cache.add(request)));
});

self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
        const names = await caches.keys();
        const obsolete = names.filter((name) => name.startsWith(cachePrefix) && name !== cacheName);
        await Promise.all(obsolete.map((name) => caches.delete(name)));
        await self.clients.claim();
    })());
});

self.addEventListener('fetch', (event) => {
    const request = event.request;
    if (request.mode !== 'navigate' || request.method !== 'GET' ||
        new URL(request.url).origin !== self.location.origin) return;

    event.respondWith(fetch(request).catch(async () => {
        const cache = await caches.open(cacheName);
        return await cache.match(offlinePage) || Response.error();
    }));
});
