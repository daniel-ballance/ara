import { resolve } from 'node:path';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  plugins: [svelte()],
  test: {
    environment: 'node',
    globals: true,
    include: ['tests/**/*.test.ts'],
    root: resolve(__dirname),
  },
});
