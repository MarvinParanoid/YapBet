import { defineConfig, devices } from '@playwright/test';

// The backend stack (PostgreSQL container yapbet-alphac-pg must be running) is started by e2e/stack/stack.py; the web
// build is served by `vite preview`, which proxies /api to it, so the browser sees one origin (api.md §1.1).
export default defineConfig({
  testDir: 'e2e',
  testMatch: /.*\.spec\.ts/,
  timeout: 60_000,
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
  use: { baseURL: 'http://localhost:4173', trace: 'retain-on-failure', ...devices['Desktop Chrome'] },
  webServer: [
    {
      command: '../backend/.venv/bin/python e2e/stack/stack.py',
      url: 'http://127.0.0.1:8000/healthz',
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: 'pipe',
      gracefulShutdown: { signal: 'SIGTERM', timeout: 15_000 },
    },
    { command: 'npm run build && npx vite preview --host 127.0.0.1', url: 'http://localhost:4173', reuseExistingServer: false, timeout: 120_000 },
  ],
});
