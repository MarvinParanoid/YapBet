import { expect, test } from '@playwright/test';
import { advance, claimWelcomeAmounts, joinForWelcomeAmount, person } from './helpers';

test.use({ locale: 'en-GB' });

test('challenge: create -> accept -> close -> propose -> disagree -> joint decider -> settlement (test clock)', async ({ browser }) => {
  test.setTimeout(180_000);
  const alice = await person(browser, 'Alice', {});
  const a = alice.page;
  await a.getByRole('button', { name: 'Got it' }).click();
  await a.getByRole('button', { name: 'New community' }).first().click();
  await a.getByLabel('Name', { exact: true }).fill('Dare Club');
  await a.getByRole('dialog').getByRole('button', { name: 'Create' }).click();
  await expect(a.getByRole('heading', { name: 'Dare Club' })).toBeVisible();
  const url = a.url();
  await a.goto(`${url}/settings`);
  await a.getByRole('button', { name: 'Create an invitation link' }).click();
  const invite = await a.getByRole('textbox', { name: 'Invite people' }).inputValue();
  const bob = await person(browser, 'Bob', { invite });
  const carol = await person(browser, 'Carol', { invite });
  await joinForWelcomeAmount(browser, alice); // the owner joined no invitation, so she has no welcome amount yet
  await claimWelcomeAmounts([alice, bob, carol]);

  // PF-06: Alice dares Bob from the members list
  await a.goto(`${url}/members`);
  await a.getByRole('listitem').filter({ hasText: 'Bob' }).getByRole('link', { name: 'Dare someone' }).click();
  await expect(a.getByLabel('Who are you daring?')).not.toHaveValue('');
  await a.getByLabel('Your claim').fill('I can run 5 km under 25 minutes');
  await a.getByLabel('Counts as YES when').fill('A timed run is under 25:00');
  await a.getByLabel('How it will be checked').fill('watch screenshot');
  await a.getByLabel('Your stake (YAP)').fill('2');
  await a.getByLabel('Their stake (YAP)').fill('2');
  await a.getByLabel(/not about violence/).check();
  await a.getByRole('button', { name: 'Send the dare' }).click();
  await expect(a.getByTestId('challenge-dispute').or(a.getByRole('heading', { name: 'I can run 5 km under 25 minutes' }))).toBeVisible();
  const challenge = a.url();

  // Bob accepts the full amount after a quote
  const b = bob.page;
  await b.goto(challenge);
  await b.getByLabel('Your stake (YAP)').fill('2');
  await expect(b.getByText('You could lose')).toBeVisible();
  await b.getByRole('button', { name: 'Accept the dare' }).click();
  await expect(b.getByText('Accepted', { exact: true }).first()).toBeVisible();

  // the dare ends (test clock); Alice proposes YES, Bob disagrees
  advance(11 * 86_400);
  await expect(async () => {
    await a.goto(challenge);
    await expect(a.getByRole('button', { name: 'Propose the outcome' })).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 30_000 });
  await a.getByRole('button', { name: 'YES', exact: true }).click();
  await a.getByLabel('Evidence link or note').fill('Run recorded at 24:10');
  await a.getByRole('button', { name: 'Propose the outcome' }).click();
  await expect(a.getByRole('heading', { name: 'Proposed outcome' })).toBeVisible();

  await b.goto(challenge);
  await b.getByLabel('Reason', { exact: true }).fill('The route was short');
  await b.getByRole('button', { name: 'Disagree' }).last().click();
  await expect(b.getByTestId('challenge-dispute')).toBeVisible();

  // H13: both name Carol, who holds no stake, as the decider
  for (const who of [alice, bob]) {
    await who.page.goto(challenge);
    await who.page.getByLabel('Decider', { exact: true }).selectOption({ label: 'Carol' });
    await who.page.getByRole('button', { name: 'Nominate a decider' }).last().click();
    await expect(who.page.getByTestId('challenge-dispute')).toBeVisible();
  }

  // Carol decides: change the outcome to NO
  const c = carol.page;
  await expect(async () => {
    await c.goto(challenge);
    await expect(c.getByRole('button', { name: 'Decide' })).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 30_000 });
  await c.getByRole('button', { name: 'Change', exact: true }).click();
  await c.getByRole('button', { name: 'NO', exact: true }).click();
  await c.getByLabel('Reason', { exact: true }).fill('The route was measured short');
  await c.getByRole('button', { name: 'Decide' }).last().click();

  // settlement: Bob wins; his history shows the payout without chain fields
  await expect(async () => {
    await b.goto(challenge);
    await expect(b.getByText('Settled', { exact: true }).first()).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 30_000 });
  await b.goto('/balance');
  await expect(b.getByText('Dare payout')).toBeVisible();
  expect(await b.locator('main').innerText()).not.toMatch(/[0-9a-f]{64}/);
  for (const x of [alice, bob, carol]) await x.ctx.close();
});
