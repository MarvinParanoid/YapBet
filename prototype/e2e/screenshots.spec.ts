/**
 * Captures the documented screenshots into docs/design/screenshots/. Run with `npm run screenshots`.
 * Desktop: 1366×900 full page; mobile: 390×844 viewport (fixed bars stay in place). The yellow prototype button
 * is hidden in the captures; everything else is the real prototype UI.
 */
import { test, type Page } from '@playwright/test';
import path from 'node:path';
import { actAs, closeDialog, onboard, openProto, protoSwitch, tick } from './helpers';

test.skip(!process.env.SCREENSHOTS, 'set SCREENSHOTS=1 (npm run screenshots)');
test.describe.configure({ mode: 'serial', timeout: 300_000 });

const OUT = path.resolve(import.meta.dirname, '../../docs/design/screenshots');
const DESKTOP = { width: 1366, height: 900 };
const MOBILE = { width: 390, height: 844 };

async function shot(page: Page, name: string, mobile = false, full = !mobile): Promise<void> {
  const tag = await page.addStyleTag({ content: '.proto-fab{display:none!important} .toasts{display:none!important}' });
  await page.waitForTimeout(120);
  await page.screenshot({ path: path.join(OUT, `${name}.jpg`), type: 'jpeg', quality: 82, fullPage: full });
  await tag.evaluate((el) => (el as Element).remove());
}

async function go(page: Page, route: string): Promise<void> {
  await page.goto(`/#${route}`);
  await page.waitForTimeout(80);
}

test('desktop EN light', async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto('/#/welcome');
  await page.evaluate(() => window.localStorage.clear());
  await page.reload();
  await shot(page, 'd01-welcome');
  await onboard(page);
  await shot(page, 'd02-home-communities');
  await go(page, '/join/GARDEN-7Q');
  await shot(page, 'd03-invitation');
  await go(page, '/c/c-lighthouse');
  await shot(page, 'd04-community-feed');
  await go(page, '/c/c-lighthouse/m/migration');
  await page.getByRole('button', { name: 'Yes', exact: true }).click();
  await page.locator('#prob').fill('65');
  await page.fill('#reason', 'Only the invoicing edge cases are left, and Olya is on them.');
  await shot(page, 'd05-market-predict');
  await go(page, '/c/c-lighthouse/m/demo');
  await shot(page, 'd06-market-hidden-identity');
  await go(page, '/c/c-lighthouse/new-market');
  await page.fill('#q', 'Will the staging cluster be retired before New Year?');
  await page.fill('#cr', 'YES if staging-old has no running pods on 31 December at 23:59. Paused pods count as running.');
  await page.fill('#src', 'Cluster dashboard');
  await shot(page, 'd07-create-market');
  await go(page, '/c/c-lighthouse/new-challenge?opponent=u-sam');
  await page.fill('#claim', 'The flaky checkout test will stay green for the whole week');
  await page.locator('#cc').fill('120');
  await shot(page, 'd08-create-challenge');
  await go(page, '/c/c-lighthouse/ch/coffee');
  await page.locator('#acc-amt').fill('40');
  await shot(page, 'd09-challenge-accept-partial');
  await page.getByRole('button', { name: 'Review' }).click();
  await shot(page, 'd09b-challenge-review-step');
  await go(page, '/activity');
  await shot(page, 'd10-my-activity');
  await go(page, '/c/c-lighthouse/m/ci');
  await page.getByRole('button', { name: 'No', exact: true }).first().click();
  await page.fill('#ev-label', 'CI analytics: Tuesday median 11:42');
  await page.fill('#ev-url', 'https://example.invalid/ci/analytics');
  await page.getByRole('button', { name: '+ Add evidence' }).click();
  await page.fill('#ev-label', 'Screenshot of the weekly chart');
  await shot(page, 'd11-resolve-with-evidence');
  await go(page, '/c/c-lighthouse/m/release');
  await page.getByRole('button', { name: 'Dispute this outcome' }).click();
  await page.fill('#dreason', 'The dashboard peaked at 97 %; the last tenant moved on Monday 7 December.');
  await shot(page, 'd12-dispute-dialog', false, false);
  await page.getByRole('button', { name: 'Open dispute' }).click();
  await shot(page, 'd13-disputed-reviewer');
  await actAs(page, 'u-mira');
  await page.getByRole('button', { name: 'Change to No' }).click();
  await actAs(page, 'u-me');
  await shot(page, 'd14-settlement-after-review');
  await go(page, '/c/c-lighthouse/m/plant');
  await page.fill('#ev-label', 'Photo of a very alive ficus');
  await page.getByRole('button', { name: '+ Add evidence' }).click();
  await page.getByRole('button', { name: 'Propose outcome' }).click();
  await page.getByRole('button', { name: /Skip to end of window/ }).click();
  await shot(page, 'd15-one-sided-refund');
  await go(page, '/c/c-lighthouse/m/meetup');
  await page.getByRole('button', { name: 'Cancel market' }).click();
  await page.fill('#creason', 'The Riga meetup itself was cancelled by the organisers.');
  await page.getByRole('button', { name: 'Cancel and refund everyone' }).click();
  await shot(page, 'd16-cancelled-event-void');
  await go(page, '/u/u-me');
  await shot(page, 'd17-profile');
  await go(page, '/c/c-lighthouse/boards');
  await shot(page, 'd18-board-results');
  await page.getByRole('button', { name: 'Forecasting', exact: true }).click();
  await shot(page, 'd19-board-forecasting');
  await go(page, '/c/c-lighthouse/points');
  await shot(page, 'd20-points-history');
  await go(page, '/c/c-lighthouse/settings');
  await shot(page, 'd21-community-settings');
  await protoSwitch(page, 'Receipt detail', 'Plain + technical');
  await go(page, '/c/c-lighthouse/m/migration');
  await page.getByRole('button', { name: 'Yes', exact: true }).click();
  await page.locator('#prob').fill('65');
  await page.getByRole('button', { name: /Put 50 points on Yes/ }).click();
  await page.locator('.rail').getByRole('link', { name: /Receipt/ }).first().click();
  await shot(page, 'd22-receipt-technical', false, false);
  await closeDialog(page);
  await go(page, '/design');
  await shot(page, 'd23-visual-directions');
  await openProto(page);
  await page.screenshot({ path: path.join(OUT, 'd24-prototype-panel.jpg'), type: 'jpeg', quality: 82 });
  await closeDialog(page);
  await openProto(page);
  await page.getByLabel('Fail the next action').check();
  await closeDialog(page);
  await go(page, '/c/c-owls/m/master');
  await page.getByRole('button', { name: 'Yes', exact: true }).click();
  await page.locator('#prob').fill('60');
  await page.getByRole('button', { name: /Put 50 points on Yes/ }).click();
  await page.waitForTimeout(200);
  const tag = await page.addStyleTag({ content: '.proto-fab{display:none!important}' });
  await page.screenshot({ path: path.join(OUT, 'd25-failure-state.jpg'), type: 'jpeg', quality: 82 });
  await tag.evaluate((el) => (el as Element).remove());
});

test('desktop RU dark', async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.goto('/#/welcome');
  await page.evaluate(() => window.localStorage.clear());
  await page.reload();
  await onboard(page, 'ru');
  await go(page, '/c/c-lighthouse');
  await shot(page, 'd30-ru-dark-feed');
  await go(page, '/c/c-lighthouse/m/migration');
  await shot(page, 'd31-ru-dark-market');
  await go(page, '/c/c-lighthouse/boards');
  await page.getByRole('button', { name: 'Прогнозы', exact: true }).click();
  await shot(page, 'd32-ru-dark-forecasting-board');
});

test('mobile EN and RU', async ({ page }) => {
  await page.setViewportSize(MOBILE);
  await page.goto('/#/welcome');
  await page.evaluate(() => window.localStorage.clear());
  await page.reload();
  await shot(page, 'm01-welcome', true);
  await onboard(page);
  await shot(page, 'm02-home', true);
  await go(page, '/join/GARDEN-7Q');
  await shot(page, 'm03-invitation', true);
  await go(page, '/c/c-lighthouse');
  await shot(page, 'm04-community-feed', true);
  await go(page, '/c/c-lighthouse/m/migration');
  await shot(page, 'm05-market-top', true);
  await page.getByRole('button', { name: 'Yes', exact: true }).click();
  await page.locator('#prob').fill('65');
  await page.locator('#predict-h').scrollIntoViewIfNeeded();
  await shot(page, 'm06-market-predict', true);
  await go(page, '/c/c-lighthouse/m/demo');
  await shot(page, 'm07-hidden-identity', true);
  await go(page, '/c/c-lighthouse/ch/coffee');
  await page.locator('#acc-amt').fill('40');
  await page.locator('#acc-h').scrollIntoViewIfNeeded();
  await shot(page, 'm08-challenge-partial', true);
  await go(page, '/c/c-lighthouse/boards');
  await shot(page, 'm09-board-results', true);
  await go(page, '/c/c-lighthouse/m/release/receipt/R1');
  await go(page, '/c/c-lighthouse/m/release');
  await page.locator('.rules-inline summary').click();
  await shot(page, 'm10-rules-inline', true);
  await openProto(page);
  await shot(page, 'm11-prototype-panel', true);
  await page.locator('dialog[open] input[type=checkbox]').first().check();
  await closeDialog(page);
  await go(page, '/c/c-lighthouse/m/migration');
  await shot(page, 'm12-long-strings', true);
  await openProto(page);
  await page.locator('dialog[open] input[type=checkbox]').first().uncheck();
  await page.locator('dialog[open]').getByRole('button', { name: 'Brand-new user', exact: false }).isVisible();
  await page.locator('dialog[open]').getByRole('button', { name: /brand-new user/i }).click();
  await page.fill('#name', 'Alex Rivera');
  await page.locator('input[type=checkbox]').check();
  await page.locator('form button[type=submit]').click();
  await page.waitForTimeout(150);
  await shot(page, 'm13-new-user-invite', true);
  await go(page, '/');
  await shot(page, 'm14-new-user-empty', true);
  await go(page, '/welcome');
  await page.getByRole('button', { name: 'RU', exact: true }).click();
  await shot(page, 'm15-ru-welcome', true);
  void tick;
});
