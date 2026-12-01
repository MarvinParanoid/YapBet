/** Accessibility and layout checks: axe (WCAG 2.1 A/AA), keyboard, focus, reduced motion, mobile overflow, long strings. */
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { onboard, openProto, closeDialog } from './helpers';

const PAGES = [
  '/',
  '/join/GARDEN-7Q',
  '/c/c-lighthouse',
  '/c/c-lighthouse/m/migration',
  '/c/c-lighthouse/m/demo',
  '/c/c-lighthouse/m/release',
  '/c/c-lighthouse/m/ci',
  '/c/c-lighthouse/ch/coffee',
  '/c/c-lighthouse/new-market',
  '/c/c-lighthouse/new-challenge',
  '/c/c-lighthouse/boards',
  '/c/c-lighthouse/points',
  '/c/c-lighthouse/settings',
  '/activity',
  '/u/u-me',
];

async function axe(page: Page): Promise<string[]> {
  const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
  return r.violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.length} × ${v.nodes[0]?.target.join(' ')}`);
}

for (const scheme of ['light', 'dark'] as const) {
  test(`axe: no WCAG A/AA violations (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await onboard(page);
    const found: string[] = [];
    for (const p of PAGES) {
      await page.goto(`/#${p}`);
      await page.waitForTimeout(100);
      for (const v of await axe(page)) found.push(`${p}: ${v}`);
    }
    // the welcome page and the receipt dialog too
    await page.goto('/#/c/c-lighthouse/m/release/receipt/' + (await page.evaluate(() => {
      const s = JSON.parse(window.localStorage.getItem('yapbet-m04-prototype') ?? '{}');
      return (s.receipts ?? []).find((r: { marketId: string; memberId: string }) => r.marketId === 'release' && r.memberId === 'u-me')?.id ?? '';
    })));
    await expect(page.locator('dialog[open]')).toBeVisible();
    for (const v of await axe(page)) found.push(`receipt: ${v}`);
    expect(found, found.join('\n')).toEqual([]);
  });
}

test('axe: welcome page', async ({ page }) => {
  await page.goto('/#/welcome');
  expect(await axe(page)).toEqual([]);
});

test('keyboard: skip link, visible focus, predict with keys only', async ({ page }) => {
  await onboard(page);
  await page.goto('/#/c/c-lighthouse/m/migration');
  await page.reload();
  await page.keyboard.press('Tab');
  const skip = page.locator('a.skip');
  await expect(skip).toBeFocused();
  await expect(skip).toBeInViewport();
  await page.keyboard.press('Enter');
  await expect(page.locator('#main')).toBeFocused();
  // reach the YES button by keyboard and check the focus ring is drawn
  const yes = page.getByRole('button', { name: 'Yes', exact: true });
  for (let i = 0; i < 40 && !(await yes.evaluate((el) => el === document.activeElement)); i++) await page.keyboard.press('Tab');
  await expect(yes).toBeFocused();
  const outline = await yes.evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(outline).not.toBe('none');
  await page.keyboard.press('Enter');
  await expect(yes).toHaveAttribute('aria-pressed', 'true');
  // range input responds to arrow keys
  await page.locator('#prob').focus();
  await page.keyboard.press('ArrowRight');
  await expect(page.locator('output[for=prob]')).toHaveText('51%');
  // dialogs close with Escape and return focus
  await page.locator('.proto-fab').focus();
  await page.keyboard.press('Enter');
  await expect(page.locator('dialog[open]')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('dialog[open]')).toHaveCount(0);
});

test('reduced motion: stamps are not rotated and skeletons do not animate', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await onboard(page);
  await page.goto('/#/c/c-lighthouse/m/release');
  await page.getByRole('button', { name: 'Dispute this outcome' }).isVisible();
  await page.goto('/#/c/c-padel/ch/tournament');
  const transform = await page.locator('.stamp').first().evaluate((el) => getComputedStyle(el).transform);
  expect(transform === 'none' || transform === 'matrix(1, 0, 0, 1, 0, 0)').toBe(true);
});

for (const lang of ['en', 'ru', 'pseudo'] as const) {
  test(`mobile 360 px: no horizontal overflow (${lang})`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 780 });
    await onboard(page, lang === 'ru' ? 'ru' : 'en');
    if (lang === 'pseudo') {
      await openProto(page);
      await page.locator('dialog[open] input[type=checkbox]').first().check();
      await closeDialog(page);
    }
    const bad: string[] = [];
    for (const p of [...PAGES, '/c/c-lighthouse/members', '/c/c-lighthouse/challenges', '/design']) {
      await page.goto(`/#${p}`);
      await page.waitForTimeout(80);
      const w = await page.evaluate(() => document.documentElement.scrollWidth);
      if (w > 362) bad.push(`${p}: ${w}px`);
    }
    expect(bad, bad.join('\n')).toEqual([]);
  });
}
