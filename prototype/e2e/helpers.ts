import { expect, type Page } from '@playwright/test';

export async function onboard(page: Page, lang: 'en' | 'ru' = 'en'): Promise<void> {
  await page.goto('/#/welcome');
  await page.evaluate(() => window.localStorage.clear());
  await page.goto('/#/welcome');
  await page.reload();
  if (lang === 'ru') await page.getByRole('button', { name: 'RU', exact: true }).click();
  await page.fill('#name', 'Alex Rivera');
  await page.locator('input[type=checkbox]').check();
  await page.locator('form button[type=submit]').click();
  await expect(page.locator('#main h1')).toBeVisible();
}

export async function openProto(page: Page): Promise<void> {
  const fab = page.locator('.proto-fab');
  if (await fab.isVisible()) await fab.click();
  else await page.locator('.topbar button').click();
  await expect(page.locator('dialog[open]')).toBeVisible();
}

export async function closeDialog(page: Page): Promise<void> {
  await page.locator('dialog[open] .dlg-head button').click();
  await expect(page.locator('dialog[open]')).toHaveCount(0);
}

export async function actAs(page: Page, memberId: string): Promise<void> {
  await openProto(page);
  await page.selectOption('#acting', memberId);
  await closeDialog(page);
}

export async function tick(page: Page, label: '+1 hour' | '+6 hours' | '+1 day' | '+3 days', times = 1): Promise<void> {
  await openProto(page);
  for (let i = 0; i < times; i++) await page.locator('dialog[open]').getByRole('button', { name: label, exact: true }).click();
  await closeDialog(page);
}

export async function protoSwitch(page: Page, group: string, option: string): Promise<void> {
  await openProto(page);
  await page.locator('dialog[open]').getByRole('group', { name: group }).getByRole('button', { name: option, exact: true }).click();
  await closeDialog(page);
}

export async function toast(page: Page, text: string | RegExp): Promise<void> {
  await expect(page.locator('.toast').filter({ hasText: text }).first()).toBeVisible();
}
