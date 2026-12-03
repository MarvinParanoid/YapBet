/**
 * Public demo as served by GitHub Pages under /YapBet/ (playwright.pages.config.ts): demo notice, reset, persistence,
 * deep links, language switching, keyboard access, no external requests, no console errors, no horizontal overflow.
 * All navigation is relative to the base URL, so the same spec runs locally and against the live site.
 * SHOTS_DIR=… saves desktop and mobile screenshots.
 */
import { expect, test, type Page } from '@playwright/test';

const shotsDir = process.env.SHOTS_DIR;
let problems: string[] = [];

test.beforeEach(async ({ page, baseURL }) => {
  problems = [];
  const origin = new URL(baseURL ?? '').origin;
  page.on('console', (m) => {
    if (m.type() === 'error' || m.type() === 'warning') problems.push(`console ${m.type()}: ${m.text()}`);
  });
  page.on('pageerror', (e) => problems.push(`page error: ${e.message}`));
  page.on('request', (r) => {
    const u = r.url();
    if (!u.startsWith('data:') && !u.startsWith('blob:') && new URL(u).origin !== origin) problems.push(`external request: ${u}`);
  });
  page.on('response', (r) => {
    if (r.status() >= 400) problems.push(`HTTP ${r.status()}: ${r.url()}`);
  });
});

test.afterEach(() => {
  expect(problems, problems.join('\n')).toEqual([]);
});

async function fresh(page: Page): Promise<void> {
  await page.goto('./');
  await page.evaluate(() => window.localStorage.clear());
  await page.reload();
  await expect(page.locator('form button[type=submit]')).toBeVisible();
}

async function onboard(page: Page): Promise<void> {
  await fresh(page);
  await page.fill('#name', 'Demo Visitor');
  await page.locator('input[type=checkbox]').check();
  await page.locator('form button[type=submit]').click();
  await expect(page.locator('#main h1')).toBeVisible();
}

async function noOverflow(page: Page): Promise<void> {
  const [sw, cw] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
  expect(sw, `horizontal overflow on ${page.url()}`).toBeLessThanOrEqual(cw);
}

async function shot(page: Page, name: string, project: string): Promise<void> {
  if (shotsDir) await page.screenshot({ path: `${shotsDir}/${project}-${name}.png`, fullPage: false });
}

async function walletBalance(page: Page): Promise<string> {
  await page.goto('./#/wallet');
  const el = page.locator('.wallet-balance');
  await expect(el).toBeVisible();
  return (await el.textContent()) ?? '';
}

test('first visit: demo indicator, explanation, no registration data, no overflow', async ({ page }, info) => {
  await fresh(page);
  const strip = page.getByRole('complementary', { name: 'Demo notice' });
  await expect(strip).toContainText('Interactive demo · Simulated YAP');
  await noOverflow(page);
  await shot(page, '01-welcome', info.project.name);

  await strip.getByRole('button', { name: 'About this demo' }).click();
  const dlg = page.locator('dialog[open]');
  for (const text of ['No real blockchain transactions occur', 'No real wallet is required', 'No registration', 'Balances and transactions are simulated', 'not the upcoming YapBet closed beta', 'never asks for a private key, seed phrase']) {
    await expect(dlg).toContainText(text);
  }
  await noOverflow(page);
  await shot(page, '02-about', info.project.name);
  await page.keyboard.press('Escape');
  await expect(page.locator('dialog[open]')).toHaveCount(0);

  // the only inputs on the welcome screen are a display name, the adult confirmation and the language switch
  await expect(page.locator('input:not([type=checkbox])')).toHaveCount(1);
  await expect(page.locator('input[type=password], input[name*=seed i], input[name*=key i]')).toHaveCount(0);
});

test('keyboard: skip link, demo notice and dialog are reachable and closable', async ({ page }) => {
  await onboard(page);
  await page.reload(); // focus starts at the document
  await page.keyboard.press('Tab');
  await expect(page.locator(':focus')).toHaveText('Skip to content');
  await page.keyboard.press('Tab');
  await expect(page.locator(':focus')).toHaveText('About this demo');
  await page.keyboard.press('Enter');
  await expect(page.locator('dialog[open]')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  await expect(page.locator(':focus')).toHaveText('About this demo');
});

test('prediction with stake and forecast, simulated deposit and withdrawal, receipt, persistence and deep link', async ({ page, context }, info) => {
  await onboard(page);
  await noOverflow(page);
  await shot(page, '03-home', info.project.name);
  expect(await walletBalance(page)).toBe('420.69 YAP');

  await page.goto('./#/c/c-lighthouse/new-market');
  await page.fill('#q', 'Will the demo survive a page reload?');
  await page.fill('#cr', 'YES if the prediction is still there after reloading the page.');
  await page.selectOption('#resolver', 'u-ilya');
  for (const cb of await page.locator('fieldset.card input[type=checkbox]').all()) await cb.check();
  await page.getByRole('button', { name: 'Publish market' }).click();
  await expect(page.locator('h1')).toHaveText('Will the demo survive a page reload?');
  const marketUrl = page.url();

  await page.getByRole('button', { name: 'Yes', exact: true }).click();
  await page.getByRole('button', { name: '10', exact: true }).click();
  await page.getByRole('button', { name: '+ Add your forecast' }).click();
  await page.locator('#prob').fill('70');
  await noOverflow(page);
  await shot(page, '04-predict', info.project.name);
  await page.getByRole('button', { name: 'Put 10 YAP on Yes' }).click();
  await expect(page.locator('.toast').filter({ hasText: 'Prediction placed' })).toBeVisible();
  expect(await walletBalance(page)).toBe('410.69 YAP');

  // simulated deposit
  await page.goto('./#/wallet/add');
  await page.getByRole('button', { name: /Simulate a deposit arriving/ }).click();
  const afterDeposit = await walletBalance(page);
  expect(afterDeposit).not.toBe('410.69 YAP');

  // simulated withdrawal
  await page.goto('./#/wallet/withdraw');
  await page.locator('#wd-amt').fill('20');
  await page.getByRole('button', { name: 'Send 20 YAP' }).click();
  await expect(page.locator('.toast').filter({ hasText: 'Withdrawal sent (simulated)' })).toBeVisible();
  await expect(page.locator('.tx-row').first()).toContainText('Sent');
  await noOverflow(page);
  await shot(page, '05-wallet', info.project.name);

  // receipt of an existing prediction (mock digests, clearly labelled)
  await page.goto('./#/c/c-lighthouse/m/release');
  await page.locator('.rail').getByRole('link', { name: /Receipt/ }).click();
  await expect(page.locator('dialog[open]').getByRole('heading', { name: 'Prediction receipt' })).toBeVisible();
  await shot(page, '06-receipt', info.project.name);
  await page.keyboard.press('Escape');

  // reload and direct link in a new tab keep the state (localStorage, hash routing)
  await page.reload();
  const balance = await walletBalance(page);
  const tab = await context.newPage();
  await tab.goto(marketUrl);
  await expect(tab.locator('h1')).toHaveText('Will the demo survive a page reload?');
  await expect(tab.getByText('Your forecast 70%')).toBeVisible();
  await tab.close();
  await page.reload();
  expect(await walletBalance(page)).toBe(balance);
});

test('language switching keeps the notice and works on every screen', async ({ page }, info) => {
  await fresh(page);
  await page.getByRole('button', { name: 'RU', exact: true }).click();
  const strip = page.locator('.demo-strip');
  await expect(strip).toContainText('Интерактивное демо · Симулированный YAP');
  await strip.getByRole('button', { name: 'Об этом демо' }).click();
  await expect(page.locator('dialog[open]')).toContainText('Это не будущая закрытая бета YapBet');
  await page.keyboard.press('Escape');
  await page.fill('#name', 'Гость');
  await page.locator('input[type=checkbox]').check();
  await page.locator('form button[type=submit]').click();
  for (const route of ['./', './#/wallet', './#/c/c-lighthouse', './#/c/c-lighthouse/m/release', './#/activity']) {
    await page.goto(route);
    await expect(page.locator('#main h1').first()).toBeVisible();
    await expect(strip).toContainText('Интерактивное демо');
    await noOverflow(page);
  }
  await shot(page, '07-ru-market', info.project.name);
  await page.reload();
  await expect(strip).toContainText('Интерактивное демо');
});

test('reset demo returns to the first visit and the original balance', async ({ page }) => {
  await onboard(page);
  await page.goto('./#/wallet/withdraw');
  await page.locator('#wd-amt').fill('20');
  await page.getByRole('button', { name: 'Send 20 YAP' }).click();
  expect(await walletBalance(page)).toBe('400.69 YAP');

  await page.getByRole('button', { name: 'About this demo' }).click();
  await page.locator('dialog[open]').getByRole('button', { name: 'Reset demo' }).click();
  await expect(page.locator('form button[type=submit]')).toBeVisible();
  await expect(page).toHaveURL(/#\/welcome$/);
  await page.reload();
  await expect(page.locator('form button[type=submit]')).toBeVisible();
  await page.locator('input[type=checkbox]').check();
  await page.locator('form button[type=submit]').click();
  expect(await walletBalance(page)).toBe('420.69 YAP');
});
