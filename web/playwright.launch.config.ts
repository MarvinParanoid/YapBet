import { defineConfig, devices } from '@playwright/test';

// The production-like launch scenario (e2e/launch.spec.ts): a SEPARATE stack on an empty database brought up with the real
// CLIs (e2e/stack/launch_stack.py), e-mail through the smtp sink into a local test relay. Run: npm run e2e:launch.
const WEB = process.env.E2E_LAUNCH_WEB_PORT ?? '4174';
const API = process.env.E2E_LAUNCH_API_PORT ?? '8001';
process.env.E2E_DATA = process.env.E2E_DATA ?? `${process.cwd()}/.e2e-launch-data`; // read by e2e/stack/ctl.py and the spec
const stackEnv = { ...process.env, E2E_API_PORT: API, E2E_APP_ORIGIN: `http://localhost:${WEB}` } as Record<string, string>;

export default defineConfig({
  testDir: 'e2e',
  testMatch: /launch\.spec\.ts/,
  timeout: 600_000,
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
  use: { baseURL: `http://localhost:${WEB}`, trace: 'retain-on-failure', ...devices['Desktop Chrome'], viewport: { width: 1280, height: 800 } },
  webServer: [
    {
      command: `${process.env.E2E_BACKEND ?? '../backend'}/.venv/bin/python e2e/stack/launch_stack.py`,
      url: `http://127.0.0.1:${API}/healthz`,
      env: stackEnv,
      reuseExistingServer: false,
      timeout: 180_000,
      stdout: 'pipe',
      gracefulShutdown: { signal: 'SIGTERM', timeout: 15_000 },
    },
    { command: `npm run build && npx vite preview --host 127.0.0.1 --port ${WEB}`, url: `http://localhost:${WEB}`, env: { ...stackEnv, E2E_WEB_PORT: WEB, VITE_API_PROXY: `http://127.0.0.1:${API}` }, reuseExistingServer: false, timeout: 120_000 },
  ],
});
