import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Builds into `dist/`, which the FastAPI app mounts at `/` when it exists. That is
// what makes draft day ONE process and one URL: a dev server that needs starting
// alongside the backend is one more thing to go wrong while the room is bidding.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // Dev-only. In a built bundle the API is same-origin, so no proxy and no CORS.
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
  build: { outDir: 'dist', emptyOutDir: true },
})
