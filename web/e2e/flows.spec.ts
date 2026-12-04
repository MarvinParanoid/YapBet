import { expect, test } from '@playwright/test';
import { advance, person, serverNow, type Person } from './helpers';

test.use({ locale: 'en-GB' });

async function community(owner: Person, name: string): Promise<{ url: string; invite: string }> {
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

test('market dispute -> member vote -> settlement, driven by the test clock', async ({ browser }) => {
  test.setTimeout(180_000);
  const alice = await person(browser, 'Alice', { yap: 0 });
  const { url, invite } = await community(alice, 'Vote Club');
  const bob = await person(browser, 'Bob', { invite, yap: 20 });
  const carol = await person(browser, 'Carol', { invite, yap: 20 });
  const dave = await person(browser, 'Dave', { invite, yap: 20 });
  // voters must not hold a position (impartial); two members without one
  const erin = await person(browser, 'Erin', { invite });
  const frank = await person(browser, 'Frank', { invite });

  // pre-check (COMMUNITY_TOO_SMALL) is not shown with 4 members; Alice creates a market that closes in 20 minutes
  const a = alice.page;
  await a.goto(`${url}/new?kind=market`);
  await expect(a.getByText(/at least 2 active members/)).toBeHidden();
  await a.getByLabel('Question').fill('Will the bus be late?');
  await a.getByLabel('Counts as YES when').fill('It arrives after 9:00');
  await a.getByLabel('How it will be checked').fill('timetable');
  const soon = new Date(serverNow() + 25 * 60_000);
  const pad = (n: number): string => String(n).padStart(2, '0');
  const local = (d: Date): string => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  await a.getByLabel('Predictions close').fill(local(soon));
  await a.getByLabel('Resolve by').fill(local(new Date(soon.getTime() + 3 * 86_400_000)));
  await a.getByLabel('Can you influence the outcome?').selectOption('NO');
  await a.getByLabel(/not about violence/).check();
  await a.getByRole('button', { name: 'Create market' }).click();
  await expect(a.getByRole('heading', { name: 'Will the bus be late?' })).toBeVisible();
  const market = a.url();

  // Bob says YES, Carol and Dave say NO; the declaration is asked once (D76)
  for (const [who, side] of [[bob, 'YES'], [carol, 'NO'], [dave, 'NO']] as const) {
    const p = who.page;
    await p.goto(market);
    await p.getByRole('button', { name: side, exact: true }).click();
    await p.getByLabel('Stake (YAP)').fill('1');
    await p.getByRole('button', { name: 'Place prediction' }).click();
    const decl = p.getByLabel('Can you influence the outcome?');
    await expect(decl.or(p.getByText('Prediction placed.'))).toBeVisible();
    if (await decl.isVisible()) {
      await decl.selectOption('NO');
      await p.getByRole('button', { name: 'Place prediction' }).click();
    }
    await expect(p.getByText('Prediction placed.')).toBeVisible();
  }

  // the market closes; the resolver proposes YES
  advance(40 * 60);
  await a.goto(market);
  await a.getByRole('button', { name: 'YES', exact: true }).click();
  await a.getByLabel('Evidence link or note').fill('The bus was 10 minutes late');
  await a.getByRole('button', { name: 'Propose outcome' }).click();
  await expect(a.getByRole('heading', { name: 'Proposed outcome' })).toBeVisible();

  // Carol disputes (no reviewer -> straight to the member vote)
  const c = carol.page;
  await c.goto(market);
  await c.getByLabel('Reason', { exact: true }).fill('It was on time');
  await c.getByRole('button', { name: 'Dispute the outcome' }).last().click();
  await expect(c.getByTestId('dispute')).toBeVisible();

  // Erin and Frank (no stake) vote NO
  for (const who of [erin, frank]) {
    await who.page.goto(market);
    await who.page.getByRole('group', { name: 'Cast your vote' }).getByRole('button', { name: 'NO', exact: true }).click();
    await expect(who.page.getByText(/Your vote: NO/)).toBeVisible();
  }

  // time passes beyond the voting deadline; the next read applies the transition
  advance(5 * 86_400);
  await expect(async () => {
    await a.goto(market);
    await expect(a.getByText('Settled', { exact: true }).first()).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 30_000 });
  await expect(a.getByText('NO', { exact: true }).first()).toBeVisible();

  // Carol's payout appears in her history without chain fields
  await c.goto('/balance');
  await expect(c.getByText('Market payout')).toBeVisible();
  expect(await c.locator('main').innerText()).not.toMatch(/[0-9a-f]{64}/);
  for (const x of [alice, bob, carol, dave, erin, frank]) await x.ctx.close();
});
