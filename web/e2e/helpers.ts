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

import { execFileSync } from 'node:child_process';
import type { Browser, BrowserContext } from '@playwright/test';

const PY = resolve(process.cwd(), process.env.E2E_BACKEND ?? '../backend', '.venv/bin/python');
/** Test-only control of the local stack (ctl.py): fund a member, advance the database test clock, create a staff account. */
export function ctl(...args: string[]): Record<string, string> {
  const out = execFileSync(PY, [resolve(process.cwd(), 'e2e/stack/ctl.py'), ...args], { encoding: 'utf8' });
  return JSON.parse(out.trim().split('\n').at(-1) ?? '{}') as Record<string, string>;
}
/** The database clock in ms (wall time plus every advance of earlier specs), for dates the server compares with its own clock. */
export const serverNow = (): number => Number(ctl('now')['now_ms']);
export const advance = (seconds: number): void => void ctl('clock', String(seconds));

export type Person = { page: Page; ctx: BrowserContext; email: string; name: string };

/** A new browser context for one person: signs up (through the invitation when given; joining by invitation credits the welcome amount). */
export async function person(browser: Browser, name: string, opts: { invite?: string } = {}): Promise<Person> {
  const ctx = await browser.newContext({ locale: 'en-GB' });
  const page = await ctx.newPage();
  const email = `${name.toLowerCase()}-${Date.now()}-${Math.floor(Math.random() * 1e4)}@example.test`;
  if (opts.invite) {
    await page.goto(new URL(opts.invite).pathname);
    await page.getByRole('button', { name: 'Sign in to join' }).click();
    await signUp(page, email, name, { fromInvite: true });
    await page.getByRole('button', { name: 'Join the community' }).click();
    await expect(page.getByRole('navigation', { name: 'Home sections' }).or(page.locator('main h1'))).toBeVisible();
  } else {
    await signUp(page, email, name);
  }
  return { page, ctx, email, name };
}

/** Alice-style owner flow: dismiss the onboarding card, create a community and an invitation link. */
export async function community(owner: Person, name: string): Promise<{ url: string; invite: string }> {
  const p = owner.page;
  await p.getByRole('button', { name: 'Got it' }).click();
  await p.getByRole('button', { name: 'New community' }).first().click();
  await p.getByLabel('Name', { exact: true }).fill(name);
  await p.getByRole('dialog').getByRole('button', { name: 'Create' }).click();
  await expect(p.getByRole('heading', { name })).toBeVisible();
  const url = p.url();
  await p.goto(`${url}/settings`);
  await p.getByRole('button', { name: 'Create an invitation link' }).click();
  return { url, invite: await p.getByRole('textbox', { name: 'Invite people' }).inputValue() };
}

/**
 * The welcome amount is decided at the first invitation join and waits while the inviter's account is younger than 7 days
 * or the community younger than 24 hours (SEC-GR3, a claimable refusal). The test clock moves time and each member then
 * claims it (claimWelcomeGrant), which is also the path a real member takes.
 */
export async function claimWelcomeAmounts(people: Person[]): Promise<void> {
  advance(8 * 86_400);
  for (const p of people) {
    await p.page.goto('/balance');
    await p.page.getByRole('button', { name: 'Claim it' }).click();
    await expect(p.page.getByTestId('grant-credited')).toBeVisible();
  }
}

/**
 * A community owner who signed up without an invitation has no welcome amount (it is decided at the first invitation join).
 * This joins them to a throwaway community through an invitation, so that {@link claimWelcomeAmounts} can credit them.
 */
export async function joinForWelcomeAmount(browser: Browser, who: Person): Promise<void> {
  const seed = await person(browser, 'Seed');
  const { invite } = await community(seed, `Seed ${Date.now() % 100000}`);
  await who.page.goto(new URL(invite).pathname);
  await who.page.getByRole('button', { name: 'Join the community' }).click();
  await expect(who.page.locator('main h1')).toBeVisible();
  await seed.ctx.close();
}
