import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';

const backend = process.env.ARA_BACKEND_URL || 'http://127.0.0.1:8000';

export default defineConfig({
  plugins: [svelte()],
  server: {
    port: 5173,
    proxy: {
      '/health': backend,
      '/telemetry/client': backend,
      '/ag-ui': backend,
      '/events': backend,
      '/ask-user': backend,
      '/commands': backend,
      '/reload': backend,
      '/sessions': backend,
      '/threads': backend,
      '/projects': backend,
      '/p': backend,
      '/fs': backend,
      '/models': backend,
      '/model': backend,
      '/reasoning': backend,
      '/permission-mode': backend,
      '/files': backend,
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2022',
  },
});
