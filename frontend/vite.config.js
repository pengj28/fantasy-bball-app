import { resolve } from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// TWO APPS, ONE BUILD. `draft/index.html` is the draft helper and `season/index.html` the
// season helper; they share `src/shared/` and one `dist/assets/`. Each backend mounts
// `dist/` and answers `/` with its own page (`api/common.py: mount_frontend`), so each app
// is still one process and one URL.
//
// In dev, one Vite server per app, because each proxies /api to a different backend:
//   npm run dev:season   -> http://localhost:5173/season/  (API on :8000)
//   npm run dev:draft    -> http://localhost:5174/draft/   (API on :8001)
const APPS = {
  season: { port: 5173, api: 'http://127.0.0.1:8000' },
  draft: { port: 5174, api: 'http://127.0.0.1:8001' },
}
const app = APPS[process.env.FBB_APP] ?? APPS.season

export default defineConfig({
  plugins: [react()],
  server: {
    port: app.port,
    // Dev-only. In a built bundle the API is same-origin, so no proxy and no CORS.
    proxy: { '/api': app.api },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    rollupOptions: {
      input: {
        draft: resolve(import.meta.dirname, 'draft/index.html'),
        season: resolve(import.meta.dirname, 'season/index.html'),
      },
    },
  },
})
