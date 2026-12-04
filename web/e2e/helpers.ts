import { readFileSync, existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, type Page } from '@playwright/test';

const OUTBOX = resolve(process.cwd(), '.e2e-data/outbox/outbox.jsonl');

/** Newest code mailed to `email` by the development file sink (never read through the UI). */
export async function latestCode(email: string): Promise<string> {
  for (let i = 0; i < 60; i++) {
    if (existsSync(OUTBOX)) {
      const msgs = readFileSync(OUTBOX, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l) as { channel: string; template: string; payload: Record<string, string> })
        .filter((m) => m.channel === 'EMAIL' && String(m.payload['to']).toLowerCase() === email.toLowerCase() && m.payload['code']);
      const last = msgs.at(-1);
      if (last) return String(last.payload['code']);
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`no code mailed to ${email}`);
}

export async function signUp(page: Page, email: string, name: string, opts: { fromInvite?: boolean } = {}): Promise<void> {
  if (!opts.fromInvite) await page.goto('/login');
  await page.getByLabel('E-mail').fill(email);
  await page.getByRole('button', { name: 'Send me a link' }).click();
  await expect(page.getByRole('heading', { name: 'Check your e-mail' })).toBeVisible();
  const code = await latestCode(email);
  await page.getByLabel('Code from the e-mail').fill(code);
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page.getByRole('heading', { name: 'Almost there' })).toBeVisible();
  await page.getByLabel('Your name').fill(name);
  await page.getByLabel(/minimum age/).check();
  await page.getByLabel(/accept the participation rules/).check();
  await page.getByRole('button', { name: 'Create account' }).click();
  if (!opts.fromInvite) await expect(page.getByTestId('welcome-card')).toBeVisible();
}
