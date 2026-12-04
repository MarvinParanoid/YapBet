import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { signUp } from './helpers';

// axe (WCAG 2.0/2.1 A and AA) on the built screens at the three target widths, EN and RU, dark only.
const WIDTHS = [360, 390, 430];

async function scan(page: Page, label: string): Promise<void> {
  const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
  expect(r.violations.map((v) => `${label}: ${v.id} ${v.nodes.map((n) => n.target.join(' ')).join(' | ')}`), label).toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(overflow, `${label}: horizontal overflow`).toBe(false);
}

test('axe and no horizontal overflow on the built screens (EN, RU, 360/390/430)', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await page.goto('/login');
  for (const w of WIDTHS) {
    await page.setViewportSize({ width: w, height: 800 });
    await scan(page, `login@${w}`);
  }
  await signUp(page, `axe-${Date.now()}@example.test`, 'Axe Tester');
  await page.getByRole('button', { name: 'New community' }).first().click();
  await page.getByLabel('Name', { exact: true }).fill('Axe Club');
  await page.getByRole('dialog').getByRole('button', { name: 'Create' }).click();
  await expect(page.getByRole('heading', { name: 'Axe Club' })).toBeVisible();
  const community = page.url();
  for (const lang of ['en', 'ru'] as const) {
    if (lang === 'ru') await page.getByRole('button', { name: 'Language' }).click();
    for (const w of WIDTHS) {
      await page.setViewportSize({ width: w, height: 800 });
      for (const path of ['/', community, `${community}/challenges`, `${community}/board`, `${community}/new?kind=market`, `${community}/new?kind=challenge`, '/balance', '/account', '/rules']) {
        await page.goto(path);
        await expect(page.locator('main h1')).toBeVisible();
        await scan(page, `${path.replace(community, '/c/…')}@${w}/${lang}`);
      }
    }
  }
  await page.goto(`${community}?pseudo=1`);
  await expect(page.locator('main h1')).toBeVisible();
  await scan(page, 'pseudo-locale community');
});
