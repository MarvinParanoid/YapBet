/**
 * The launch scenario: a closed-alpha Standalone deployment from an EMPTY database to a settled market, through the
 * production web build. `npm run e2e:launch` (playwright.launch.config.ts, own stack: e2e/stack/launch_stack.py).
 *
 * CLI steps (run by the stack, in order, see launch_stack.py): yapbet-migrate bootstrap --mode STANDALONE; yapbet-migrate
 * upgrade; yapbet-admin init-mode --mode STANDALONE --issuance-cap 10000000000; yapbet-admin register-log-key;
 * yapbet-admin bootstrap-ledger; yapbet-admin create-staff --role OPERATOR; yapbet-admin staff-passkey-enrolment;
 * yapbet-admin publish-grant-policy (default policy: 100 YAP; without a policy welcome amounts are paused).
 * At the end: yapbet-admin invariant-check --full.
 *
 * Not used: file sink, funding helpers, direct database writes, authentication bypasses. The only test-only object is the
 * database test clock (advanced to pass the 7-day inviter age, the 24 h community age, the step-up window, the market
 * close and the 48 h dispute window).
 */
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';

test.use({ locale: 'en-GB' });

const DATA = process.env.E2E_DATA ?? resolve(process.cwd(), '.e2e-launch-data');
const SMTP_LOG = join(DATA, 'smtp', 'messages.jsonl');
const SHOTS = join(homedir(), 'Projects/YapBet-evidence/alpha-screens');
const PY = resolve(process.cwd(), process.env.E2E_BACKEND ?? '../backend', '.venv/bin/python');

function ctl(...args: string[]): Record<string, string> {
  const out = execFileSync(PY, [resolve(process.cwd(), 'e2e/stack/ctl.py'), ...args], { encoding: 'utf8', env: { ...process.env, E2E_DATA: DATA } });
  return JSON.parse(out.trim().split('\n').at(-1) ?? '{}') as Record<string, string>;
}
const advance = (s: number): void => void ctl('clock', String(s));
const serverNow = (): number => Number(ctl('now')['now_ms']);

/** The newest code mailed to `to` through the SMTP test relay (the code is read from the plain-text message). */
async function mailedCode(to: string, notBefore = 0): Promise<string> {
  for (let i = 0; i < 80; i++) {
    if (existsSync(SMTP_LOG)) {
      const msgs = readFileSync(SMTP_LOG, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l) as { to: string[]; subject: string; body: string })
        .filter((m) => m.to.some((x) => x.toLowerCase() === to.toLowerCase()) && /code/i.test(m.subject));
      const fresh = msgs.slice(notBefore);
      const m = fresh.at(-1);
      const code = m ? /^ {4}([A-Za-z0-9 ]+?)\s*$/m.exec(m.body)?.[1]?.replace(/ /g, '') : undefined;
      if (code) return code;
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`no code mailed to ${to}`);
}
const mailCount = (to: string): number => (existsSync(SMTP_LOG)
  ? readFileSync(SMTP_LOG, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l) as { to: string[]; subject: string }).filter((m) => m.to.some((x) => x.toLowerCase() === to.toLowerCase()) && /code/i.test(m.subject)).length
  : 0);

/** Desktop (1280x800) and mobile (390x844) screenshots of the current screen, evidence for the owner. */
async function shot(page: Page, name: string): Promise<void> {
  mkdirSync(SHOTS, { recursive: true });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(SHOTS, `${name}-desktop-1280x800.png`) });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(SHOTS, `${name}-mobile-390x844.png`) });
  await page.setViewportSize({ width: 1280, height: 800 });
}

async function emailSignIn(page: Page, email: string): Promise<void> {
  const before = mailCount(email);
  await page.getByLabel('E-mail').fill(email);
  await page.getByRole('button', { name: 'Send me a link' }).click();
  await expect(page.getByRole('heading', { name: 'Check your e-mail' })).toBeVisible();
  await page.getByLabel('Code from the e-mail').fill(await mailedCode(email, before));
  await page.getByRole('button', { name: 'Continue' }).click();
}

async function register(page: Page, email: string, name: string, fromInvite = false): Promise<void> {
  if (!fromInvite) await page.goto('/login');
  await emailSignIn(page, email);
  await expect(page.getByRole('heading', { name: 'Almost there' })).toBeVisible();
  await page.getByLabel('Your name').fill(name);
  await page.getByLabel(/minimum age/).check();
  await page.getByLabel(/accept the participation rules/).check();
  await page.getByRole('button', { name: 'Create account' }).click();
}

async function newContext(browser: Browser): Promise<{ ctx: BrowserContext; page: Page }> {
  const ctx = await browser.newContext({ locale: 'en-GB', viewport: { width: 1280, height: 800 } });
  return { ctx, page: await ctx.newPage() };
}

const pad = (n: number): string => String(n).padStart(2, '0');
const local = (d: Date): string => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

test('launch: empty database to a settled market, ledger reconciled', async ({ browser }) => {
  const stamp = Date.now();
  const operator = JSON.parse(readFileSync(join(DATA, 'operator.json'), 'utf8')) as { email: string; enrolment_code: string };

  // ---------------------------------------------------------------- operator: e-mail, passkey enrolment, passkey sign-in
  const op = await newContext(browser);
  const o = op.page;
  const cdp = await op.ctx.newCDPSession(o);
  await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', { options: { protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
  await o.goto('/login');
  await emailSignIn(o, operator.email);
  await expect(o.getByText(/Signed in as/)).toBeVisible();
  await o.goto('/staff');
  await o.getByText('Register your passkey').click();
  await o.getByLabel('Enrolment code').fill(operator.enrolment_code);
  await o.getByRole('button', { name: 'Register passkey' }).click();
  await expect(o.locator('p[role="status"]')).toHaveText('OK');
  // staff sign in by e-mail and confirm actions with the passkey (SEC-ST3); the signed-out console points to the e-mail sign-in
  await o.goto('/account');
  await o.getByRole('button', { name: 'Sign out', exact: true }).first().click();
  await o.goto('/login');
  await o.getByRole('link', { name: 'Staff sign-in' }).click();
  await expect(o.getByRole('link', { name: 'Sign in with e-mail' })).toBeVisible();
  await o.getByRole('link', { name: 'Sign in with e-mail' }).click();
  await emailSignIn(o, operator.email);
  await expect(o.getByText(/Signed in as/)).toBeVisible();
  await o.goto('/staff');
  await expect(o.getByRole('button', { name: 'Economy' })).toBeVisible();
  await o.getByRole('button', { name: 'Economy' }).click();
  await expect(o.getByTestId('eco-cap')).toHaveText('10,000 YAP');
  await expect(o.getByTestId('eco-issued')).toHaveText('0 YAP');
  await expect(o.getByTestId('eco-budget')).toHaveText('0 YAP');
  await shot(o, '01-operator-economy-empty');

  // ---------------------------------------------------------------- Alice: real e-mail registration, community
  const alice = await newContext(browser);
  const a = alice.page;
  const aliceEmail = `alice-${stamp}@example.test`;
  await register(a, aliceEmail, 'Alice');
  await expect(a.getByTestId('welcome-card')).toBeVisible();
  await shot(a, '02-onboarding-disclosure');
  await a.getByRole('button', { name: 'Got it' }).click();
  await a.getByRole('button', { name: 'New community' }).first().click();
  await a.getByLabel('Name', { exact: true }).fill('Launch Club');
  await a.getByRole('dialog').getByRole('button', { name: 'Create' }).click();
  await expect(a.getByRole('heading', { name: 'Launch Club' })).toBeVisible();
  const club = a.url();
  await shot(a, '03-community-created');

  // time passes: the inviter account must be 7 days old and the community 24 h old for the welcome amount; this also ends
  // the operator's step-up window, so the issuance below asks for a fresh passkey confirmation
  advance(8 * 86_400);

  // ---------------------------------------------------------------- operator issues YAP into the grant budget (UI)
  await o.reload();
  if (await o.getByRole('link', { name: 'Sign in with e-mail' }).isVisible().catch(() => false)) { // the session aged out with the clock
    await o.getByRole('link', { name: 'Sign in with e-mail' }).click();
    await emailSignIn(o, operator.email);
    await expect(o.getByText(/Signed in as/)).toBeVisible();
    await o.goto('/staff');
  }
  await o.getByRole('button', { name: 'Economy' }).click();
  await expect(o.getByTestId('staff-economy')).toBeVisible();
  await o.getByLabel('Amount (YAP)').fill('1000');
  await o.getByLabel(/^Reason \(at least/).fill('Launch: fund the grant budget for the first welcome amounts');
  await o.getByRole('button', { name: 'Review', exact: true }).click();
  await expect(o.getByTestId('issue-confirm')).toContainText('1,000 YAP');
  await shot(o, '04-operator-issuance-confirmation');
  await o.getByRole('button', { name: 'Confirm issuance', exact: true }).click();
  await expect(o.getByTestId('issue-done')).toHaveText('Issued 1,000 YAP. Remaining cap: 9,000 YAP.');
  await expect(o.getByTestId('eco-issued')).toHaveText('1,000 YAP');
  await expect(o.getByTestId('eco-budget')).toHaveText('1,000 YAP');
  await shot(o, '05-operator-economy-issued');

  // ---------------------------------------------------------------- Alice: two invitations; Bob and Carol register by e-mail
  await a.goto(club);
  if (await a.getByLabel('E-mail').isVisible().catch(() => false)) await emailSignIn(a, aliceEmail); // the session aged out with the clock
  await a.goto(`${club}/settings`);
  await a.getByRole('button', { name: 'Create an invitation link' }).click();
  const inviteBob = await a.getByRole('textbox', { name: 'Invite people' }).inputValue();
  await shot(a, '06-community-settings-invitation');
  await a.goto(`${club}/settings`); // the screen holds one link at a time: a second visit creates the second invitation
  await a.getByRole('button', { name: 'Create an invitation link' }).click();
  await expect(a.getByRole('textbox', { name: 'Invite people' })).not.toHaveValue(inviteBob);
  const inviteCarol = await a.getByRole('textbox', { name: 'Invite people' }).inputValue();

  const people: { name: string; ctx: BrowserContext; page: Page; email: string }[] = [];
  for (const [name, invite] of [['Bob', inviteBob], ['Carol', inviteCarol]] as const) {
    const c = await newContext(browser);
    const email = `${name.toLowerCase()}-${stamp}@example.test`;
    await c.page.goto(new URL(invite).pathname);
    await c.page.getByRole('button', { name: 'Sign in to join' }).click();
    await register(c.page, email, name, true);
    await c.page.getByRole('button', { name: 'Join the community' }).click();
    await expect(c.page.locator('main h1')).toBeVisible();
    people.push({ name, ...c, email });
  }
  const [bob, carol] = people as [typeof people[0], typeof people[0]];
  for (const p of people) {
    await p.page.goto('/balance');
    const waiting = p.page.getByTestId('grant-waiting');
    await expect(waiting.or(p.page.getByTestId('grant-credited'))).toBeVisible();
    if (await waiting.isVisible()) console.log(`WELCOME ${p.name}: ${await waiting.innerText()}`);
    await expect(p.page.getByTestId('available')).toHaveText(/^100 YAP$/); // the 100 YAP welcome grant, from the grant budget
  }
  await shot(bob.page, '07-balance-welcome-grant');

  // ---------------------------------------------------------------- Alice creates a market; Bob and Carol take opposite sides
  await a.goto(`${club}/new?kind=market`);
  await a.getByLabel('Question').fill('Will the launch ship by Friday?');
  await a.getByLabel('Counts as YES when').fill('The release is tagged by Friday 18:00');
  await a.getByLabel('How it will be checked').fill('The release tag in the repository');
  const soon = new Date(serverNow() + 25 * 60_000);
  await a.getByLabel('Predictions close').fill(local(soon));
  await a.getByLabel('Resolve by').fill(local(new Date(soon.getTime() + 5 * 86_400_000)));
  await a.getByLabel('Can you influence the outcome?').selectOption('NO');
  await a.getByLabel(/not about violence/).check();
  await a.getByRole('button', { name: 'Create market' }).click();
  await expect(a.getByRole('heading', { name: 'Will the launch ship by Friday?' })).toBeVisible();
  const market = a.url();
  await shot(a, '08-market-created');

  for (const [who, side] of [[bob, 'YES'], [carol, 'NO']] as const) {
    const p = who.page;
    await p.goto(market);
    await p.getByRole('button', { name: side, exact: true }).click();
    await p.getByLabel('Stake (YAP)').fill('10');
    await p.getByRole('button', { name: 'Place prediction' }).click();
    const decl = p.getByLabel('Can you influence the outcome?');
    await expect(decl.or(p.getByText('Prediction placed.'))).toBeVisible();
    if (await decl.isVisible()) {
      await decl.selectOption('NO');
      await p.getByRole('button', { name: 'Place prediction' }).click();
    }
    await expect(p.getByText('Prediction placed.')).toBeVisible();
  }
  await shot(bob.page, '09-prediction-placed');

  // ---------------------------------------------------------------- close, resolve (resolver flow), dispute window passes, settlement
  advance(40 * 60);
  await a.goto(market);
  await a.getByRole('button', { name: 'YES', exact: true }).click();
  await a.getByLabel('Evidence link or note').fill('The release v1.0 was tagged on Thursday');
  await a.getByRole('button', { name: 'Propose outcome' }).click();
  await expect(a.getByRole('heading', { name: 'Proposed outcome' })).toBeVisible();
  await shot(a, '10-outcome-proposed');
  advance(3 * 86_400);
  await expect(async () => {
    await a.goto(market);
    await expect(a.getByText('Settled', { exact: true }).first()).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 60_000 });
  await shot(a, '11-market-settled');

  // ---------------------------------------------------------------- balances, history, receipts, board
  await bob.page.goto('/balance');
  await expect(bob.page.getByTestId('available')).toHaveText(/^110 YAP$/);
  await expect(bob.page.getByText('Market payout')).toBeVisible();
  await shot(bob.page, '12-bob-balance-history');
  await carol.page.goto('/balance');
  await expect(carol.page.getByTestId('available')).toHaveText(/^90 YAP$/);
  await bob.page.goto(`${club}/board`);
  await expect(async () => {
    await bob.page.reload();
    await expect(bob.page.getByTestId('board-row').first()).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 60_000 });
  await shot(bob.page, '13-board');
  await o.goto('/staff');
  if (await o.getByRole('link', { name: 'Sign in with e-mail' }).isVisible().catch(() => false)) { // the session aged out with the clock
    await o.getByRole('link', { name: 'Sign in with e-mail' }).click();
    await emailSignIn(o, operator.email);
    await expect(o.getByText(/Signed in as/)).toBeVisible();
    await o.goto('/staff');
  }
  await o.getByRole('button', { name: 'Economy' }).click();
  await expect(o.getByTestId('eco-budget')).toHaveText('800 YAP'); // 1,000 issued - 2 x 100 granted
  await shot(o, '14-operator-economy-after');

  // ---------------------------------------------------------------- the ledger reconciles
  const check = ctl('admin', 'invariant-check', '--full');
  expect(check['code'], `${check['out']}${check['err']}`).toBe('0');
  expect(JSON.parse((check['out'] ?? '').trim().split('\n').at(-1) ?? '{}')).toMatchObject({ ok: true });

  for (const c of [op, alice, bob, carol]) await c.ctx.close();
});
