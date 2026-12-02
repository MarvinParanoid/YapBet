/** Owner flows A–I driven through the UI (mock state, no backend). */
import { expect, test } from '@playwright/test';
import { actAs, onboard, protoSwitch, tick, toast } from './helpers';

test.beforeEach(async ({ page }) => {
  await onboard(page);
});

test('A: join a community — joining moves no YAP (one balance across communities)', async ({ page }) => {
  await page.getByRole('link', { name: 'Open invite' }).first().click();
  await expect(page.locator('h1')).toHaveText('Allotment No. 9');
  await expect(page.getByText('Joining a community never moves YAP.', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'Join community' }).click();
  await toast(page, 'Welcome to Allotment No. 9!');
  await expect(page.locator('.big-figure')).toHaveText('420.69 YAP');
});

test('W: YAP wallet — simulated withdrawal is sent, then confirmed when the clock moves', async ({ page }) => {
  await page.goto('/#/wallet');
  await expect(page.locator('.wallet-balance')).toHaveText('420.69 YAP');
  await expect(page.getByText('simulated test-network transactions', { exact: false })).toBeVisible();
  await expect(page.locator('.tx-chain code').first()).toHaveText(/^tx [0-9a-f]{8}…[0-9a-f]{6}$/);
  await page.getByRole('link', { name: '↑ Send to your wallet' }).click();
  await page.locator('#wd-amt').fill('20');
  await expect(page.locator('.figure-tile').filter({ hasText: 'You will receive' })).toContainText('19.999 YAP');
  await page.getByRole('button', { name: 'Send 20 YAP' }).click();
  await toast(page, 'Withdrawal sent (simulated)');
  await expect(page.locator('.wallet-balance')).toHaveText('400.69 YAP');
  await expect(page.locator('.tx-row').first()).toContainText('Sent');
  await tick(page, '+1 hour');
  await expect(page.locator('.tx-row').first()).toContainText('Confirmed');
});

test('B: create a market, opposing predictions, close, resolve, pay out', async ({ page }) => {
  await page.goto('/#/c/c-lighthouse/new-market');
  await page.fill('#q', 'Will the staging cluster be retired before New Year?');
  await page.fill('#cr', 'YES if staging-old has no running pods on 31 December at 23:59.');
  await page.selectOption('#resolver', 'u-ilya');
  for (const cb of await page.locator('fieldset.card input[type=checkbox]').all()) await cb.check();
  await page.getByRole('button', { name: 'Publish market' }).click();
  await toast(page, 'Market published');
  await expect(page.locator('h1')).toHaveText('Will the staging cluster be retired before New Year?');

  await page.getByRole('button', { name: 'Yes', exact: true }).click();
  await page.getByRole('button', { name: '10', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Put 10 YAP on Yes' })).toBeVisible();
  // forecast is optional by default (D29): this prediction carries none and will not be scored
  await expect(page.getByText('Gross payout')).toBeVisible();
  await page.getByRole('button', { name: 'Put 10 YAP on Yes' }).click();
  await toast(page, 'Prediction placed');

  await actAs(page, 'u-mira');
  await page.getByRole('button', { name: 'No', exact: true }).click();
  await page.locator('#amt').fill('5');
  await page.getByRole('button', { name: '+ Add your forecast' }).click();
  await page.locator('#prob').fill('40');
  await page.getByRole('button', { name: 'Put 5 YAP on No' }).click();
  await toast(page, 'Prediction placed');

  await tick(page, '+3 days', 2);
  await actAs(page, 'u-ilya');
  await expect(page.getByRole('heading', { name: 'Resolve this market' })).toBeVisible();
  await page.getByRole('button', { name: 'Propose outcome' }).click();
  await toast(page, 'Add at least one piece of evidence.');
  await page.fill('#ev-label', 'Cluster dashboard screenshot');
  await page.getByRole('button', { name: '+ Add evidence' }).click();
  await page.getByRole('button', { name: 'Propose outcome' }).click();
  await toast(page, 'Outcome proposed');
  await page.getByRole('button', { name: /Skip to end of window/ }).click();
  await actAs(page, 'u-me');
  await expect(page.locator('.stamp').first()).toHaveText(/Settled · Yes/);
  await expect(page.getByText('You received 15 YAP')).toBeVisible();
});

test('C: challenge accepted with a smaller amount, unmatched stake released, resolved', async ({ page }) => {
  await page.goto('/#/c/c-lighthouse/ch/coffee');
  await page.locator('#acc-amt').fill('4');
  await expect(page.getByText('They then risk 10 YAP; 5 YAP goes back to them right away.')).toBeVisible();
  await page.getByRole('button', { name: 'Review' }).click();
  await expect(page.getByText('Returned to them now (unmatched)')).toBeVisible();
  await page.getByRole('button', { name: 'Confirm and accept' }).click();
  await toast(page, 'Challenge accepted.');
  await expect(page.getByText('10 ↔ 4')).toBeVisible();
  await expect(page.getByText('Returned to Sam Okafor')).toBeVisible();
  await expect(page.locator('.figure-tile').filter({ hasText: 'Returned to Sam Okafor' })).toContainText('5');

  await tick(page, '+3 days', 6);
  await page.getByRole('button', { name: 'No', exact: true }).click();
  await page.fill('#ev-label', 'Kitchen photo: no machine');
  await page.getByRole('button', { name: '+ Add evidence' }).click();
  await page.getByRole('button', { name: 'Propose outcome' }).click();
  await toast(page, 'Outcome proposed');
  await actAs(page, 'u-sam');
  await page.getByRole('button', { name: 'Confirm', exact: true }).click();
  await expect(page.locator('.stamp')).toHaveText(/Settled/);
  await actAs(page, 'u-me');
  await expect(page.locator('tr.me')).toContainText('+14');
});

test('D: one-sided market refunds stakes and keeps forecasts scored', async ({ page }) => {
  await page.goto('/#/c/c-lighthouse/m/plant');
  await page.fill('#ev-label', 'Photo of a very alive ficus');
  await page.getByRole('button', { name: '+ Add evidence' }).click();
  await page.getByRole('button', { name: 'Propose outcome' }).click();
  await page.getByRole('button', { name: /Skip to end of window/ }).click();
  await expect(page.getByText('Only one side had YAP, so everyone got their stake back.')).toBeVisible();
  await expect(page.getByText('Forecasts scored', { exact: true })).toBeVisible();
  await expect(page.locator('.stamp').first()).toHaveText(/Refunded/);
});

test('E: cancel an invalid market, refund without scoring', async ({ page }) => {
  await page.goto('/#/c/c-lighthouse/m/meetup');
  await page.getByRole('button', { name: 'Cancel market' }).click();
  await page.fill('#creason', 'The Riga meetup itself was cancelled by the organisers.');
  await page.getByRole('button', { name: 'Cancel and refund everyone' }).click();
  await toast(page, 'Market cancelled');
  await expect(page.getByText('Forecasts not scored', { exact: true })).toBeVisible();
  await expect(page.locator('.stamp').first()).toHaveText(/Void · refunded/);
});

test('F: dispute a resolution and reach a reviewed outcome', async ({ page }) => {
  await page.goto('/#/c/c-lighthouse/m/release');
  await page.getByRole('button', { name: 'Dispute this outcome' }).click();
  await page.fill('#dreason', 'The dashboard peaked at 97 %; the last tenant moved on Monday 7 December.');
  await page.getByRole('button', { name: 'Open dispute' }).click();
  await toast(page, 'Dispute opened.');
  await expect(page.getByText('an admin without a position in this market')).toBeVisible();
  await actAs(page, 'u-mira');
  await page.getByRole('button', { name: 'Change to No' }).click();
  await toast(page, 'Decision recorded');
  await actAs(page, 'u-me');
  await expect(page.locator('.stamp').first()).toHaveText(/Settled · No/);
  await expect(page.getByText(/You received 14 YAP/)).toBeVisible();
});

test('F2: dispute with nobody eligible falls back to a refund', async ({ page }) => {
  await page.goto('/#/c/c-padel/m/court');
  await page.getByRole('button', { name: 'No', exact: true }).click();
  await page.getByRole('button', { name: /Put 5 YAP on No/ }).click();
  await tick(page, '+3 days', 1);
  await tick(page, '+6 hours', 1);
  await actAs(page, 'u-zoe');
  await page.fill('#ev-label', 'Email from the club');
  await page.getByRole('button', { name: '+ Add evidence' }).click();
  await page.getByRole('button', { name: 'Propose outcome' }).click();
  await actAs(page, 'u-me');
  await page.getByRole('button', { name: 'Dispute this outcome' }).click();
  await page.fill('#dreason', 'The email offers 20:30, not 20:00.');
  await page.getByRole('button', { name: 'Open dispute' }).click();
  await expect(page.locator('.stamp').first()).toHaveText(/Void · refunded/);
});

test('G: switch between economic and forecasting leaderboards', async ({ page }) => {
  await page.goto('/#/c/c-lighthouse/boards');
  await expect(page.getByRole('columnheader', { name: 'Net' })).toBeVisible();
  await page.getByRole('button', { name: 'Forecasting', exact: true }).click();
  await expect(page.getByRole('columnheader', { name: 'Brier' })).toBeVisible();
  await expect(page.getByText('provisional').first()).toBeVisible();
  await expect(page.getByText(/of 10 forecasts/).first()).toBeVisible();
  await expect(page.getByText('Fewer than 10 scored forecasts')).toBeVisible();
});

test('H: inspect a prediction receipt', async ({ page }) => {
  await protoSwitch(page, 'Receipt detail', 'Plain + technical');
  await page.goto('/#/c/c-lighthouse/m/release');
  await page.locator('.rail').getByRole('link', { name: /Receipt/ }).click();
  const dlg = page.locator('dialog[open]');
  await expect(dlg.getByRole('heading', { name: 'Prediction receipt' })).toBeVisible();
  await expect(dlg.getByText('Technical details (placeholders)')).toBeVisible();
  await expect(dlg.getByText('they are not real hashes or signatures', { exact: false })).toBeVisible();
  await expect(dlg.locator('.hash').first()).toHaveText(/^[0-9a-f]{64}$/);
});

test('I: Hidden Identity market and its visibility restrictions', async ({ page }) => {
  await page.goto('/#/c/c-padel/new-market');
  await page.getByText('More settings').click();
  await expect(page.locator('input[name=vis]').nth(1)).toBeDisabled();
  await expect(page.getByText('Available in communities of 4 or more.')).toBeVisible();

  await page.goto('/#/c/c-owls/m/master');
  await expect(page.getByText('Too few predictions to show totals (fewer than 3).').first()).toBeVisible();
  await page.getByRole('button', { name: 'Yes', exact: true }).click();
  await page.getByRole('button', { name: '5', exact: true }).click();
  await page.getByRole('button', { name: '+ Add your forecast' }).click();
  await page.locator('#prob').fill('55');
  await page.getByRole('button', { name: /Put 5 YAP on Yes/ }).click();
  await toast(page, 'Prediction placed');
  await expect(page.getByText('Too few predictions to show totals (fewer than 3).').first()).toBeVisible();
  await tick(page, '+1 hour');
  await expect(page.getByText('Predictors: 3–4')).toBeVisible();
  await expect(page.getByText(/Participant 3 \(you\)/)).toBeVisible();
  await expect(page.getByText('Tomás Ruiz')).toHaveCount(0);
});

test('failure and boundary states are shown, not swallowed', async ({ page }) => {
  await page.goto('/#/c/c-lighthouse/m/migration');
  await page.getByRole('button', { name: 'Yes', exact: true }).click();
  await page.locator('#amt').fill('30');
  await page.getByRole('button', { name: /Put 30 YAP on Yes/ }).click();
  await expect(page.locator('.err')).toHaveText('That goes over the community’s per-market cap.');
  await page.locator('#amt').fill('2');
  const { openProto, closeDialog } = await import('./helpers');
  await openProto(page);
  await page.getByLabel('Fail the next action').check();
  await closeDialog(page);
  await page.getByRole('button', { name: /Put 2 YAP on Yes/ }).click();
  await toast(page, 'Could not save (simulated failure)');
  await page.getByRole('button', { name: /Put 2 YAP on Yes/ }).click();
  await toast(page, 'Prediction placed');
});
