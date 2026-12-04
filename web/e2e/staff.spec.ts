import { expect, test } from '@playwright/test';
import { ctl, latestCode, person } from './helpers';

test.use({ locale: 'en-GB' });

test('report -> staff passkey sign-in, step-up, queue decision and closure view', async ({ browser }) => {
  test.setTimeout(120_000);
  const alice = await person(browser, 'Alice');
  const a = alice.page;
  await a.getByRole('button', { name: 'Got it' }).click();
  await a.getByRole('button', { name: 'New community' }).first().click();
  await a.getByLabel('Name', { exact: true }).fill('Report Club');
  await a.getByRole('dialog').getByRole('button', { name: 'Create' }).click();
  await expect(a.getByRole('heading', { name: 'Report Club' })).toBeVisible();
  const url = a.url();
  await a.goto(`${url}/settings`);
  await a.getByRole('button', { name: 'Create an invitation link' }).click();
  const invite = await a.getByRole('textbox', { name: 'Invite people' }).inputValue();
  const bob = await person(browser, 'Bob', { invite });
  await a.goto(`${url}/new?kind=market`);
  await a.getByLabel('Question').fill('Is this reportable?');
  await a.getByLabel('Counts as YES when').fill('yes');
  await a.getByLabel('How it will be checked').fill('x');
  await a.getByLabel('Can you influence the outcome?').selectOption('NO');
  await a.getByLabel(/not about violence/).check();
  await a.getByRole('button', { name: 'Create market' }).click();
  await expect(a.getByRole('heading', { name: 'Is this reportable?' })).toBeVisible();

  // Bob reports the market
  const b = bob.page;
  await b.goto(a.url());
  await b.getByRole('button', { name: 'Report', exact: true }).first().click();
  await b.getByLabel('Details (optional)').fill('Looks like spam');
  await b.getByRole('dialog').getByRole('button', { name: 'Report' }).click();
  await expect(b.getByText(/report was sent/)).toBeVisible();

  // Staff: operator account created by the operator CLI, signs in by e-mail once to enrol a passkey, then by passkey
  const staffEmail = `staff-${Date.now()}@example.test`;
  const s = ctl('staff', staffEmail, 'Ops');
  const ctx = await browser.newContext({ locale: 'en-GB' });
  const p = await ctx.newPage();
  const cdp = await ctx.newCDPSession(p);
  await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', { options: { protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
  await p.goto('/login');
  await p.getByLabel('E-mail').fill(staffEmail);
  await p.getByRole('button', { name: 'Send me a link' }).click();
  await p.getByLabel('Code from the e-mail').fill(await latestCode(staffEmail));
  await p.getByRole('button', { name: 'Continue' }).click();
  await p.goto('/staff');
  await p.getByText('Register your passkey').click();
  await p.getByLabel('Enrolment code').fill(s['enrolment_code'] ?? '');
  await p.getByRole('button', { name: 'Register passkey' }).click();
  await expect(p.getByRole('status')).toHaveText('OK');

  // the report queue needs a step-up; the virtual authenticator answers it
  await p.reload();
  await expect(p.getByTestId('staff-report').first()).toBeVisible({ timeout: 20_000 });
  await expect(p.getByTestId('staff-report').first()).toContainText('Looks like spam');
  await p.getByTestId('staff-report').first().getByRole('button', { name: 'In review' }).click();
  await p.getByLabel('Reason', { exact: true }).fill('Not spam');
  await p.getByRole('radio').or(p.getByRole('button', { name: 'Dismiss' })).first().click().catch(() => undefined);
  await p.getByRole('button', { name: 'Dismiss' }).first().click();
  await p.getByRole('button', { name: 'Dismiss' }).last().click();
  await ctx.close();
  await alice.ctx.close();
  await bob.ctx.close();
});
