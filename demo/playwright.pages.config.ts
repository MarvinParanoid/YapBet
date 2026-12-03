import { defineConfig, devices } from '@playwright/test';

/**
 * Checks the static build as GitHub Pages serves it, under the /YapBet/ subpath.
 * Local: `npm run e2e:pages` (builds and serves dist at http://localhost:4175/YapBet/).
 * Live:  `PAGES_URL=https://marvinparanoid.github.io/YapBet/ npm run e2e:pages`.
 */
const live = process.env.PAGES_URL;

export default defineConfig({
  testDir: './e2e',
  testMatch: 'pages.spec.ts',
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: live ?? 'http://localhost:4175/YapBet/',
    trace: 'off',
    actionTimeout: 10_000,
  },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1366, height: 900 } } },
    { name: 'mobile', use: { ...devices['Desktop Chrome'], viewport: { width: 375, height: 812 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 } },
  ],
  webServer: live
    ? undefined
    : { command: 'npm run build && node scripts/serve-pages.mjs 4175', url: 'http://localhost:4175/YapBet/', reuseExistingServer: false, timeout: 120_000 },
});
