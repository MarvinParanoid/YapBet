import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { claimWelcomeAmounts, community, person, signUp } from './helpers';

test.use({ locale: 'en-GB' });

async function axe(page: Page, label: string): Promise<void> {
  const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
  expect(r.violations.map((v) => `${label}: ${v.id} ${v.nodes.map((n) => n.target.join(' ')).join(' | ')}`), label).toEqual([]);
}


async function newMarket(page: Page, url: string, question: string, opts: { exclude?: string; subject?: string; hidden?: boolean } = {}): Promise<string> {
  await page.goto(`${url}/new?kind=market`);
  await page.getByLabel('Question').fill(question);
  await page.getByLabel('Counts as YES when').fill('It happens');
  await page.getByLabel('How it will be checked').fill('the news');
  if (opts.subject) await page.getByLabel('About a member (optional)').selectOption({ label: opts.subject });
  if (opts.hidden) await page.getByLabel('Who sees predictions').selectOption('NAMES_HIDDEN');
  if (opts.exclude) await page.getByTestId('exclusions').getByLabel(opts.exclude).check();
  await page.getByLabel('Can you influence the outcome?').selectOption('NO');
  await page.getByLabel(/not about violence/).check();
  await page.getByRole('button', { name: 'Create market' }).click();
  await expect(page.getByRole('heading', { name: question })).toBeVisible();
  return page.url();
}

test('CF1: capabilities drive the disclosure; NOT_AVAILABLE_IN_MODE; the currency name stays out of gameplay', async ({ page }) => {
  await signUp(page, `alice-${Date.now()}@example.test`, 'Alice');
  const card = page.getByTestId('welcome-card');
  await expect(card).toContainText('YAP credits (YC)');
  await expect(card).toContainText('not backed by a blockchain');
  await expect(card).toContainText('no money value');
  await expect(card).not.toContainText('YapChain');
  await axe(page, 'home onboarding card');

  // the public descriptor: Standalone, no issuance number
  const caps = (await (await page.request.get('/api/v1/capabilities')).json()) as { data: { mode: string; economy: Record<string, unknown>; capabilities: Record<string, boolean> } };
  expect(caps.data.mode).toBe('STANDALONE');
  expect(caps.data.economy['backed']).toBe(false);
  expect(caps.data.economy['external_value']).toBe(false);
  expect(caps.data.capabilities['deposits']).toBe(false);
  expect(caps.data.capabilities['withdrawals']).toBe(false);
  expect(caps.data.capabilities['welcome_grants']).toBe(true);
  expect(JSON.stringify(caps)).not.toMatch(/issued|issuance_cap|remaining/);

  // a chain-only operation answers 404 NOT_AVAILABLE_IN_MODE (the UI offers no such view)
  const dep = await page.request.get('/api/v1/users/me/wallet/deposit-instructions');
  expect(dep.status()).toBe(404);
  const problem = (await dep.json()) as { code: string; params: { reason: string; capability: string } };
  expect(problem.code).toBe('NOT_FOUND');
  expect(problem.params.reason).toBe('NOT_AVAILABLE_IN_MODE');
  expect(problem.params.capability).toBe('deposits');

  // rules and technical view: accurate, never a chain claim
  await page.goto('/rules');
  await expect(page.getByTestId('rules-currency-0')).toContainText('YAP credits (YC)');
  await expect(page.getByTestId('rules-currency-1')).toContainText('can issue more of this currency, up to a fixed limit');
  const tech = page.getByTestId('technical-view');
  await expect(tech).toContainText(String(caps.data.economy['id']));
  await expect(tech).toContainText('Backed by a blockchain');
  await expect(tech).toContainText('Not issued in this deployment');
  expect(await page.locator('article').innerText()).not.toMatch(/YapChain|simulat|demo/i);
  await axe(page, 'rules with technical view');

  // balance: ordinary gameplay writes YAP, offers no deposit or withdrawal views, and shows no receipts placeholder
  await page.goto('/balance');
  await expect(page.getByTestId('available')).toHaveText(/^0 YAP$/);
  const main = await page.locator('main').innerText();
  expect(main).not.toMatch(/deposit|withdraw|receipts are not available/i);
  expect(main.replace(/Technical details[\s\S]*$/, '')).not.toMatch(/credits|\bYC\b/);
  await page.locator('summary', { hasText: 'Technical details' }).click();
  await expect(page.getByTestId('technical-view')).toContainText('YAP credits (YC)');
  await axe(page, 'balance with technical view');
});

test('welcome amount at the first invitation join (no account receipt) and the Board tab', async ({ browser }) => {
  test.setTimeout(120_000);
  const alice = await person(browser, 'Alice');
  const { url, invite } = await community(alice, 'Board Club');
  const bob = await person(browser, 'Bob', { invite });
  const carol = await person(browser, 'Carol', { invite });

  // the grant is decided at the join; the inviter's account and the community are brand new, so it waits (claimable refusal)
  await bob.page.goto('/balance');
  await expect(bob.page.getByTestId('grant-waiting')).toContainText('Try again later');
  await expect(bob.page.getByTestId('available')).toHaveText('0 YAP');
  await axe(bob.page, 'balance with a waiting welcome amount');
  // time passes (test clock); each member claims it: credited, in the balance and in the history, with no account receipt
  await claimWelcomeAmounts([bob, carol]);
  await expect(bob.page.getByTestId('grant-credited')).toContainText('100 YAP');
  await expect(bob.page.getByTestId('available')).toHaveText('100 YAP');
  await expect(bob.page.getByText('Welcome amount').first()).toBeVisible();
  await expect(bob.page.getByRole('listitem').filter({ hasText: 'Welcome amount' })).toBeVisible();
  await axe(bob.page, 'balance with a credited welcome amount');

  // Board: the current season, both boards, members not listed yet, the privacy hint
  const p = alice.page;
  await p.goto(`${url}/board`);
  const board = p.getByTestId('board');
  await expect(board).toBeVisible();
  await expect(p.getByLabel('Season')).toContainText('Current');
  await expect(board.getByText('Nothing on this board yet.')).toBeVisible();
  await expect(p.getByText(/Not listed yet \(3\)/)).toBeVisible();
  await expect(p.getByTestId('board-privacy')).toContainText('hidden names count only after a season is final');
  await axe(p, 'board results');
  await p.getByRole('button', { name: 'Forecasting' }).click();
  await expect(p.getByText(/Not listed yet \(3\)/)).toBeVisible();
  await p.getByText(/Not listed yet/).click();
  await expect(p.getByText('0 of 10 scored forecasts').first()).toBeVisible();
  await axe(p, 'board forecasting');
  await carol.ctx.close();
  await bob.ctx.close();
  await alice.ctx.close();
});

test('PF-01/PF-02: exclusions at creation; the excluded member sees only their own status and the refusal', async ({ browser }) => {
  test.setTimeout(150_000);
  const alice = await person(browser, 'Alice');
  const { url, invite } = await community(alice, 'Exclusion Club');
  const bob = await person(browser, 'Bob', { invite });
  const carol = await person(browser, 'Carol', { invite });
  const dave = await person(browser, 'Dave', { invite }); // names-hidden markets need 4 members

  const market = await newMarket(alice.page, url, 'Will the party end early?', { exclude: 'Bob' });
  await expect(alice.page.getByTestId('excluded-list')).toContainText('Bob');
  await axe(alice.page, 'market with exclusion (creator)');

  // Bob: the status about himself, no way to predict, and the API refusal names the reason
  const b = bob.page;
  await b.goto(market);
  await expect(b.getByTestId('excluded-note')).toContainText('has not allowed you to take part');
  await expect(b.getByRole('button', { name: 'Place prediction' })).toHaveCount(0);
  await expect(b.getByTestId('excluded-list')).toHaveCount(0);
  await axe(b, 'market with exclusion (excluded member)');
  const session = (await (await b.request.get('/api/v1/auth/session')).json()) as { data: { csrf_token: string } };
  const mid = market.split('/m/')[1] ?? '';
  const refused = await b.request.post(`/api/v1/markets/${mid}/predictions`, {
    headers: { 'X-CSRF-Token': session.data.csrf_token, 'Idempotency-Key': crypto.randomUUID(), Origin: new URL(b.url()).origin },
    data: { side: 'YES', stake: '1000000', probability: null, influence_declaration: 'NO' },
  });
  expect(refused.status()).toBe(403);
  const body = (await refused.json()) as { code: string; params: { reason: string } };
  expect(body.code).toBe('NOT_ELIGIBLE');
  expect(body.params.reason).toBe('EXCLUDED_BY_CREATOR');
  // the refusal reveals nothing about anyone else
  expect(JSON.stringify(body)).not.toMatch(/Carol|Alice|excluded_member/);

  // Carol (not excluded) sees nothing about exclusions and can predict
  const c = carol.page;
  await c.goto(market);
  await expect(c.getByRole('button', { name: 'Place prediction' })).toBeVisible();
  await expect(c.getByTestId('excluded-note')).toHaveCount(0);
  await expect(c.getByTestId('excluded-list')).toHaveCount(0);
  expect(await c.locator('main').innerText()).not.toMatch(/exclud|not allowed you/i);

  // names-hidden market: the same, and nothing about the exclusion for the others
  const hidden = await newMarket(alice.page, url, 'Will the cake survive?', { exclude: 'Bob', hidden: true });
  await b.goto(hidden);
  await expect(b.getByTestId('excluded-note')).toBeVisible();
  await c.goto(hidden);
  await expect(c.getByRole('button', { name: 'Place prediction' })).toBeVisible();
  expect(await c.locator('main').innerText()).not.toMatch(/exclud|not allowed you|Bob/i);
  await dave.page.goto(hidden);
  await expect(dave.page.getByRole('button', { name: 'Place prediction' })).toBeVisible();
  expect(await dave.page.locator('main').innerText()).not.toMatch(/exclud|not allowed you|Bob/i);
  for (const x of [alice, bob, carol, dave]) await x.ctx.close();
});

test('D86: the creator revises a draft before consent; the subject is told and asked again with the new text', async ({ browser }) => {
  test.setTimeout(150_000);
  const alice = await person(browser, 'Alice');
  const { url, invite } = await community(alice, 'Consent Club');
  const bob = await person(browser, 'Bob', { invite });
  const a = alice.page;
  const b = bob.page;

  const market = await newMarket(a, url, 'Will Bob run a marathon?', { subject: 'Bob' });
  await expect(a.getByText('Waiting for consent').first()).toBeVisible();
  await axe(a, 'pending consent (creator)');

  // Bob reads version 1
  await b.goto(market);
  await expect(b.getByTestId('consent-version')).toContainText('version 1');

  // Alice changes the wording; the page now shows the new version and her history lists two
  await a.getByLabel('Question').fill('Will Bob run a full marathon this year?');
  await a.getByRole('button', { name: 'Save new wording' }).click();
  await expect(a.getByTestId('draft-saved')).toBeVisible();
  await expect(a.getByRole('heading', { name: 'Will Bob run a full marathon this year?' })).toBeVisible();
  await a.getByText('2 versions').click();
  await expect(a.getByTestId('draft-version')).toHaveCount(2);
  await expect(a.getByTestId('draft-version').first()).toContainText('Current');

  // Bob's stale page: consenting is refused (nothing opens on a stale read), the latest text is loaded, he is asked again
  await b.getByRole('button', { name: 'I agree' }).click();
  await expect(b.getByRole('alert')).toContainText('The wording changed in the meantime');
  await expect(b.getByRole('heading', { name: 'Will Bob run a full marathon this year?' })).toBeVisible();
  await expect(b.getByTestId('consent-version')).toContainText('version 2');
  await axe(b, 'pending consent (subject)');

  // the in-app notification says the wording changed
  await b.goto('/?tab=notifications');
  await expect(b.getByText('The wording of a market about you changed').first()).toBeVisible();

  // he agrees to what is on screen and the market opens
  await b.goto(market);
  await b.getByRole('button', { name: 'I agree' }).click();
  await expect(b.getByText('Open', { exact: true }).first()).toBeVisible();
  await a.goto(market);
  await expect(a.getByText('Open', { exact: true }).first()).toBeVisible();
  await expect(a.getByTestId('draft-panel')).toHaveCount(0); // no revisions once the market is open
  await alice.ctx.close();
  await bob.ctx.close();
});
