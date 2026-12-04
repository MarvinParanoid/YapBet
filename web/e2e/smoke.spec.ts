import { expect, test } from '@playwright/test';
import { signUp } from './helpers';

test.use({ locale: 'en-GB' });

test('sign up, create a community, a market, predict, comment; balance shows no chain fields', async ({ page, browser }) => {
  const email = `alice-${Date.now()}@example.test`;
  await signUp(page, email, 'Alice');
  // onboarding card (SC-3) is the only place with the currency disclosure on Home
  await expect(page.getByTestId('welcome-card')).toContainText('no money value');
  await page.getByRole('button', { name: 'Got it' }).click();

  await page.getByRole('button', { name: 'New community' }).first().click();
  await page.getByLabel('Name', { exact: true }).fill('Smoke Club');
  await page.getByRole('dialog').getByRole('button', { name: 'Create' }).click();
  await expect(page.getByRole('heading', { name: 'Smoke Club' })).toBeVisible();
  await expect(page.getByTestId('dare-cta')).toBeVisible(); // PF-06

  // Invitation: Alice creates a link, Bob (second browser context) signs up through it and joins.
  const communityUrl = page.url();
  await page.goto(`${communityUrl}/settings`);
  await page.getByRole('button', { name: 'Create an invitation link' }).click();
  const link = await page.getByRole('textbox', { name: 'Invite people' }).inputValue();
  const bob = await browser.newContext({ locale: 'en-GB' });
  const bp = await bob.newPage();
  await bp.goto(new URL(link).pathname);
  await expect(bp.getByRole('heading', { name: 'Smoke Club' })).toBeVisible();
  await bp.getByRole('button', { name: 'Sign in to join' }).click();
  await signUp(bp, `bob-${Date.now()}@example.test`, 'Bob', { fromInvite: true });
  await expect(bp.getByRole('button', { name: 'Join the community' })).toBeVisible();
  await bp.getByRole('button', { name: 'Join the community' }).click();
  await expect(bp.getByRole('heading', { name: 'Smoke Club' })).toBeVisible();

  await page.goto(communityUrl);
  await page.getByRole('link', { name: 'New market' }).click();
  await page.getByLabel('Question').fill('Will it rain on Friday?');
  await page.getByLabel('Counts as YES when').fill('The weather service reports rain');
  await page.getByLabel('How it will be checked').fill('weather.example');
  await page.getByLabel('Can you influence the outcome?').selectOption('NO');
  await page.getByLabel(/not about violence/).check();
  await page.getByRole('button', { name: 'Create market' }).click();
  await expect(page.getByRole('heading', { name: 'Will it rain on Friday?' })).toBeVisible();
  await expect(page.getByText('Resolved by:')).toBeVisible(); // PF-07

  // PF-05: probability collapsed by default
  await expect(page.getByLabel('Probability of YES (1–99 %)')).toBeHidden();
  const marketUrl = page.url();

  // Bob sees the market; PF-07 resolver is named; PF-05 probability collapsed; no YAP yet -> mapped error, no crash
  await bp.goto(marketUrl);
  await expect(bp.getByRole('heading', { name: 'Will it rain on Friday?' })).toBeVisible();
  await expect(bp.getByText('Resolved by:')).toBeVisible();
  await expect(bp.getByLabel('Probability of YES (1–99 %)')).toBeHidden();
  await bp.getByLabel('Stake (YAP)').fill('0.5');
  await expect(bp.getByTestId('quote')).toBeVisible();
  await bp.getByRole('button', { name: 'Place prediction' }).click();
  // the server asks for an influence declaration first (D76), then refuses for lack of YAP
  await bp.getByLabel('Can you influence the outcome?').selectOption('NO');
  await bp.getByRole('button', { name: 'Place prediction' }).click();
  await expect(bp.getByRole('alert')).toContainText('Not enough YAP');

  await page.goto(marketUrl);
  await page.getByLabel('Add a comment').fill('Good question');
  await page.getByRole('button', { name: 'Post' }).click();
  await expect(page.getByText('Good question')).toBeVisible();

  // PF-06: Bob can dare Alice from the member list
  await bp.goto(`${communityUrl}/members`);
  await bp.getByRole('link', { name: 'Dare someone' }).last().click();
  await expect(bp.getByRole('heading', { name: 'Dare someone' })).toBeVisible();

  await page.getByRole('link', { name: 'Balance' }).first().click();
  await expect(page.getByTestId('available')).toBeVisible();
  const text = await page.locator('main').innerText();
  expect(text).not.toMatch(/[0-9a-f]{64}/);
  await bob.close();
});
