import { defineConfig } from 'vite';

const backend = 'http://127.0.0.1:8080';
export default defineConfig({
  base: '/dashboard/',
  build: { rollupOptions: { output: { manualChunks: { charts: ['recharts'] } } } },
  server: { host: '127.0.0.1', proxy: { '/api': backend, '/approvals': backend, '/kill': backend } },
});
