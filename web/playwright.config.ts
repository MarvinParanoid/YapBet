import { defineConfig, devices } from '@playwright/test';

// The backend stack (PostgreSQL container yapbet-alphac-pg must be running) is started by e2e/stack/stack.py; the web
// build is served by `vite preview`, which proxies /api to it, so the browser sees one origin (api.md §1.1).
// Ports are overridable (E2E_WEB_PORT, E2E_API_PORT) so several worktrees can run their suites side by side.
const WEB = process.env.E2E_WEB_PORT ?? '4173';
const API = process.env.E2E_API_PORT ?? '8000';
const stackEnv = { ...process.env, E2E_API_PORT: API, E2E_APP_ORIGIN: `http://localhost:${WEB}` } as Record<string, string>;

export default defineConfig({
  testDir: 'e2e',
  testMatch: /.*\.spec\.ts/,
  testIgnore: /launch\.spec\.ts/,
  timeout: 60_000,
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
  use: { baseURL: `http://localhost:${WEB}`, trace: 'retain-on-failure', ...devices['Desktop Chrome'] },
  webServer: [
    {
      command: `${process.env.E2E_BACKEND ?? '../backend'}/.venv/bin/python e2e/stack/stack.py`,
      url: `http://127.0.0.1:${API}/healthz`,
      env: stackEnv,
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: 'pipe',
      gracefulShutdown: { signal: 'SIGTERM', timeout: 15_000 },
    },
    { command: `npm run build && npx vite preview --host 127.0.0.1 --port ${WEB}`, url: `http://localhost:${WEB}`, env: { ...stackEnv, E2E_WEB_PORT: WEB, VITE_API_PROXY: `http://127.0.0.1:${API}` }, reuseExistingServer: false, timeout: 120_000 },
  ],
});
