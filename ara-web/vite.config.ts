import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';

import { BUILTIN_PRESETS } from './src/lib/themePresets.ts';

const backend = process.env.ARA_BACKEND_URL || 'http://127.0.0.1:8000';
const devPort = Number(process.env.ARA_VITE_PORT) || 5173;
const allowedHostsEnv = process.env.ARA_VITE_ALLOWED_HOSTS?.trim();
const allowedHosts = allowedHostsEnv
  ? allowedHostsEnv
      .split(',')
      .map((h) => h.trim())
      .filter(Boolean)
  : undefined;

export default defineConfig({
  plugins: [
    svelte(),
    {
      name: 'ara-theme-bootstrap',
      transformIndexHtml(html) {
        const colors = Object.fromEntries(BUILTIN_PRESETS.map(({ id, canvas }) => [id, canvas]));
        return html.replace('/* @theme-preset-colors */ {}', JSON.stringify(colors));
      },
    },
  ],
  server: {
    port: devPort,
    strictPort: Boolean(process.env.ARA_VITE_PORT),
    ...(allowedHosts ? { allowedHosts } : {}),
    proxy: {
      '/health': backend,
      '/agents': backend,
      '/context': backend,
      '/extensions': backend,
      '/plugins': backend,
      '/mcp': backend,
      '/trust': backend,
      '/canvases': backend,
      '/debug/perf': backend,
      '/telemetry/client': backend,
      '/ag-ui': backend,
      '/a2ui': backend,
      '/customizations': backend,
      '/ext': backend,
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
