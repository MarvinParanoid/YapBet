/// <reference types="vitest/config" />
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Same-origin API (api.md §1.1, no CORS): dev and preview proxy /api to the backend (default http://127.0.0.1:8000).
const target = process.env.VITE_API_PROXY ?? 'http://127.0.0.1:8000';
const proxy = { '/api': { target, changeOrigin: false } };

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, strictPort: true, proxy },
  preview: { port: Number(process.env.E2E_WEB_PORT ?? 4173), strictPort: true, proxy },
  test: { environment: 'jsdom', include: ['src/**/*.test.{ts,tsx}'], restoreMocks: true },
});
