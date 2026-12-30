import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { createHash } from 'node:crypto'

function offlineShell() {
  return {
    name: 'sutra-offline-shell',
    apply: 'build',
    generateBundle(_, bundle) {
      const assets = [
        '/',
        ...Object.keys(bundle)
          .filter(name => name.startsWith('assets/'))
          .map(name => '/' + name),
      ]
      const version = createHash('sha256').update(assets.join('|')).digest('hex').slice(0, 12)
      this.emitFile({
        type: 'asset',
        fileName: 'sw.js',
        source: `
const CACHE = 'sutra-shell-${version}';
const ASSETS = ${JSON.stringify(assets)};
const EXCLUDED_PREFIXES = ['/api/', '/docs', '/redoc', '/openapi.json', '/portal', '/health'];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE).then(cache => cache.addAll(ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(
        keys
          .filter(key => (key.startsWith('sutra-shell-') || key.startsWith('resolve-shell-')) && key !== CACHE)
          .map(key => caches.delete(key))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (EXCLUDED_PREFIXES.some(prefix => url.pathname === prefix || url.pathname.startsWith(prefix))) {
    return;
  }
  const accept = (req.headers.get('accept') || '').toLowerCase();
  if (req.mode === 'navigate' && accept.includes('text/html')) {
    event.respondWith(
      fetch(req).catch(() => caches.match('/', { ignoreVary: true }))
    );
    return;
  }
  if (url.pathname.startsWith('/assets/')) {
    event.respondWith(
      caches.match(req.url, { ignoreVary: true }).then(cached => cached || fetch(req))
    );
  }
});
`,
      })
    },
  }
}

export default defineConfig({
  plugins: [react(), tailwindcss(), offlineShell()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/health': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
