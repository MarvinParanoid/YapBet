import AxeBuilder from '@axe-core/playwright';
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
  await expect(p.getByText(/Signed in as/)).toBeVisible();
  await p.goto('/staff');
  await p.getByText('Register your passkey').click();
  await p.getByLabel('Enrolment code').fill(s['enrolment_code'] ?? '');
  await p.getByRole('button', { name: 'Register passkey' }).click();
  await expect(p.locator('p[role="status"]')).toHaveText('OK');

  // the report queue needs a step-up; the virtual authenticator answers it
  await p.reload();
  const report = p.getByTestId('staff-report').first();
  await expect(report).toBeVisible({ timeout: 20_000 });
  await expect(report).toContainText('Looks like spam');
  await report.getByRole('button', { name: 'In review' }).click();
  await report.getByRole('button', { name: 'Dismiss', exact: true }).click();
  await report.getByLabel('Reason', { exact: true }).fill('Not spam');
  await report.getByRole('button', { name: 'Dismiss', exact: true }).last().click();
  await expect(p.getByText('No open reports.')).toBeVisible();

  // Standalone economy view and issuance (OPERATOR, step-up): the suite issued 50 000 YAP into the grant budget at start
  await p.getByRole('button', { name: 'Economy' }).click();
  await expect(p.getByTestId('eco-cap')).toHaveText('100,000 YAP');
  await expect(p.getByTestId('eco-issued')).toHaveText('50,000 YAP');
  await expect(p.getByTestId('eco-remaining')).toHaveText('50,000 YAP');
  await p.getByLabel('Amount (YAP)').fill('5');
  await p.getByLabel(/^Reason \(at least/).fill('Top up the grant budget for the e2e run');
  await p.getByRole('button', { name: 'Review', exact: true }).click();
  await p.getByRole('button', { name: 'Confirm issuance', exact: true }).click();
  await expect(p.getByTestId('issue-done')).toHaveText('Issued 5 YAP. Remaining cap: 49,995 YAP.');
  await expect(p.getByTestId('eco-issued')).toHaveText('50,005 YAP');
  const axeResult = await new AxeBuilder({ page: p }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
  expect(axeResult.violations.map((v) => `${v.id} ${v.nodes.map((n) => n.target.join(' ')).join(' | ')}`)).toEqual([]);

  // staff closes the community; the closure progress view then answers
  await p.getByRole('button', { name: 'Communities' }).click();
  await p.getByLabel('Community id').fill(url.split('/c/')[1] ?? '');
  await p.getByLabel('Reason', { exact: true }).fill('Closing after the report');
  await p.getByRole('button', { name: 'Close the community' }).click();
  await expect(p.getByTestId('closure')).toBeVisible();
  await ctx.close();
  await alice.ctx.close();
  await bob.ctx.close();
});
