/**
 * Teaser capture (promotional media, not a regression test). Run with:
 *   TEASER=1 REC_DIR=/some/scratch npx playwright test e2e/teaser.spec.ts
 * Writes PNG screenshots of the real prototype UI to docs/media/teaser/screens/ and records the GIF flow as
 * CDP screencast frames (one folder per segment) under REC_DIR; tools in docs/media/teaser/src/ assemble them.
 * A drawn cursor and a caption chip are injected only into the recording context; everything else is the
 * unmodified prototype.
 */
import { expect, test, type Browser, type BrowserContext, type CDPSession, type Locator, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { en } from '../src/i18n/en';
import { ru } from '../src/i18n/ru';

test.skip(!process.env.TEASER, 'set TEASER=1 to capture teaser media');
test.describe.configure({ mode: 'serial', timeout: 600_000 });

type Lang = 'en' | 'ru';
const DICT = { en, ru };
const BASE = 'http://localhost:4174';
const SHOTS = path.resolve(import.meta.dirname, '../../docs/media/teaser/originals/screens');
const REC = process.env.REC_DIR ?? path.resolve(import.meta.dirname, '../../.teaser-rec');
const YAP10 = 10_000_000;
const MARKET = '/c/c-podliva/m/sprint42';

async function newPage(browser: Browser, opts: { width: number; height: number; scale: number; mobile?: boolean; cursor?: boolean }): Promise<{ ctx: BrowserContext; page: Page }> {
  const ctx = await browser.newContext({
    baseURL: BASE, viewport: { width: opts.width, height: opts.height }, deviceScaleFactor: opts.scale,
    isMobile: opts.mobile ?? false, hasTouch: opts.mobile ?? false, colorScheme: 'light', reducedMotion: 'no-preference',
  });
  if (opts.cursor) await ctx.addInitScript(CURSOR);
  return { ctx, page: await ctx.newPage() };
}

/** Recording aid only: an arrow cursor that follows real mouse events, with a click ripple. */
const CURSOR = `
window.addEventListener('DOMContentLoaded', () => {
  const c = document.createElement('div');
  c.id = 'rec-cursor';
  c.innerHTML = '<svg width="26" height="26" viewBox="0 0 24 24"><path d="M4 2l15 9.5-6.6 1.3L9.2 19z" fill="#141417" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  Object.assign(c.style, { position: 'fixed', left: '0', top: '0', zIndex: '2147483647', pointerEvents: 'none', transform: 'translate(-100px,-100px)', filter: 'drop-shadow(0 1px 2px rgba(0,0,0,.35))' });
  document.body.appendChild(c);
  // guard: every value the sidebar balance shows while recording is logged and checked by the test
  window.__balances = [];
  const seen = () => { if (window.__paused) return; const el = document.querySelector('.side-wallet-amt .num'); const v = el && el.textContent; if (v && window.__balances[window.__balances.length - 1] !== v) window.__balances.push(v); };
  new MutationObserver(seen).observe(document.body, { subtree: true, childList: true, characterData: true });
  seen();
  document.addEventListener('mousemove', (e) => { c.style.transform = 'translate(' + (e.clientX - 3) + 'px,' + (e.clientY - 2) + 'px)'; }, true);
  document.addEventListener('mousedown', (e) => {
    const r = document.createElement('div');
    Object.assign(r.style, { position: 'fixed', left: (e.clientX - 18) + 'px', top: (e.clientY - 18) + 'px', width: '36px', height: '36px', borderRadius: '50%', border: '2px solid #4a40d4', zIndex: '2147483646', pointerEvents: 'none', transition: 'transform .45s ease-out, opacity .45s ease-out', opacity: '0.9' });
    document.body.appendChild(r);
    requestAnimationFrame(() => { r.style.transform = 'scale(1.8)'; r.style.opacity = '0'; });
    setTimeout(() => r.remove(), 500);
  }, true);
});`;

async function onboard(page: Page, lang: Lang): Promise<void> {
  await page.goto('/#/welcome');
  await page.evaluate(() => window.localStorage.clear());
  await page.reload();
  if (lang === 'ru') await page.getByRole('button', { name: 'RU', exact: true }).click();
  await page.fill('#name', 'Alex Rivera');
  await page.locator('input[type=checkbox]').check();
  await page.locator('form button[type=submit]').click();
  await expect(page.locator('#main h1')).toBeVisible();
  await page.evaluate(() => {
    const k = 'yapbet-demo';
    const st = JSON.parse(window.localStorage.getItem(k) ?? '{}');
    st.proto = { ...st.proto, theme: 'light' };
    window.localStorage.setItem(k, JSON.stringify(st));
  });
  await page.reload();
}

async function go(page: Page, route: string): Promise<void> {
  await page.goto(`/#${route}`);
  await page.waitForTimeout(120);
  await page.evaluate(() => window.scrollTo(0, 0));
}

async function shot(page: Page, file: string): Promise<void> {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tag = await page.addStyleTag({ content: '.proto-fab{display:none!important} .toasts{display:none!important}' });
  await page.waitForTimeout(150);
  await page.screenshot({ path: file, type: 'png' });
  await tag.evaluate((el) => (el as Element).remove());
}

async function openProto(page: Page): Promise<void> {
  const fab = page.locator('.proto-fab');
  if (await fab.isVisible()) await fab.click();
  else await page.locator('.topbar button').click();
  await expect(page.locator('dialog[open]')).toBeVisible();
}

async function closeDialog(page: Page): Promise<void> {
  await page.locator('dialog[open] .dlg-head button').click();
  await expect(page.locator('dialog[open]')).toHaveCount(0);
}

async function actAs(page: Page, id: string): Promise<void> {
  await openProto(page);
  await page.selectOption('#acting', id);
  await closeDialog(page);
}

/** End of Sprint 42 on the prototype clock, resolver proposes YES with evidence, dispute window skipped. */
async function resolveSprint(page: Page, lang: Lang, glide?: (l: Locator) => Promise<void>): Promise<void> {
  const t = DICT[lang];
  const click = async (l: Locator): Promise<void> => (glide ? glide(l) : l.click());
  await openProto(page);
  const dlg = page.locator('dialog[open]');
  await click(dlg.getByRole('button', { name: t.proto.threeDays, exact: true }));
  await click(dlg.getByRole('button', { name: t.proto.threeDays, exact: true }));
  await page.selectOption('#acting', 'u-petrovich');
  await page.waitForTimeout(glide ? 250 : 0);
  await closeDialog(page);
  await page.locator('#ev-label').scrollIntoViewIfNeeded();
  await page.locator('#ev-label').fill(lang === 'ru' ? 'Доска спринта: 3 задачи уехали в №43' : 'Sprint board: 3 tasks moved to #43');
  await click(page.getByRole('button', { name: `+ ${t.resolve.addEvidence}` }));
  await click(page.getByRole('button', { name: t.resolve.submit, exact: true }));
  await click(page.getByRole('button', { name: `⏩ ${t.resolve.finalizeNow}` }));
  await actAs(page, 'u-me');
  await page.evaluate(() => window.scrollTo(0, 0));
}

async function placeTen(page: Page, lang: Lang, glide?: (l: Locator) => Promise<void>): Promise<void> {
  const t = DICT[lang];
  const click = async (l: Locator): Promise<void> => (glide ? glide(l) : l.click());
  await click(page.getByRole('button', { name: t.common.yes, exact: true }));
  await click(page.getByRole('button', { name: lang === 'ru' ? '10' : '10', exact: true }));
  const submit = page.getByRole('button', { name: t.predict.submit(t.common.yes, t.yap(YAP10)) });
  await expect(submit).toBeVisible();
  if (!glide) return;
  await click(submit);
}

// ----------------------------------------------------------------------------------------------- screenshots

for (const lang of ['ru', 'en'] as const) {
  for (const device of ['desktop', 'mobile'] as const) {
    test(`screens ${lang} ${device}`, async ({ browser }) => {
      const t = DICT[lang];
      const { ctx, page } = device === 'desktop'
        ? await newPage(browser, { width: 1440, height: 900, scale: 2 })
        : await newPage(browser, { width: 390, height: 844, scale: 3, mobile: true });
      const out = (n: string): string => path.join(SHOTS, lang, device, `${n}.png`);
      await onboard(page, lang);

      await go(page, '/c/c-podliva');
      await shot(page, out('01-community-feed'));
      await go(page, MARKET);
      await shot(page, out('02-market-details'));
      await go(page, '/c/c-podliva/ch/daily');
      await shot(page, out('06-person-to-person-challenge'));
      await go(page, '/wallet');
      await shot(page, out('07-yap-wallet-and-history'));
      await go(page, '/c/c-podliva/boards');
      await page.locator('.tabs').scrollIntoViewIfNeeded();
      await page.evaluate(() => window.scrollBy(0, -16));
      await shot(page, out('08-leaderboard'));
      await go(page, MARKET);

      await placeTen(page, lang);
      if (device === 'mobile') await page.locator('#amt').scrollIntoViewIfNeeded();
      if (device === 'mobile') await page.evaluate(() => window.scrollBy(0, 120));
      await shot(page, out('03-placing-yap-prediction'));
      await page.getByRole('button', { name: t.predict.submit(t.common.yes, t.yap(YAP10)) }).click();
      await page.locator('a', { hasText: t.market.viewReceipt }).first().click();
      await expect(page.locator('dialog[open]')).toBeVisible();
      await shot(page, out('04-prediction-receipt'));
      await closeDialog(page);

      await resolveSprint(page, lang);
      await expect(page.getByText(t.settlement.youGot(t.yap(15_000_000)))).toBeVisible();
      await page.getByText(t.settlement.youGot(t.yap(15_000_000))).scrollIntoViewIfNeeded();
      await page.evaluate((d) => window.scrollBy(0, d), device === 'desktop' ? -220 : -160);
      await shot(page, out('05-resolved-market-payout'));
      await go(page, '/wallet');
      await shot(page, out('09-wallet-after-payout'));
      await ctx.close();
    });
  }
}

// ----------------------------------------------------------------------------------------------- recording

class Recorder {
  private cdp!: CDPSession;
  private dir = '';
  private frames: { f: string; ts: number }[] = [];
  private n = 0;
  constructor(private page: Page, private root: string) {}

  async init(): Promise<void> {
    this.cdp = await this.page.context().newCDPSession(this.page);
    this.cdp.on('Page.screencastFrame', (ev: { data: string; metadata: { timestamp?: number }; sessionId: number }) => {
      if (this.dir) {
        const f = `${String(this.n++).padStart(5, '0')}.jpg`;
        fs.writeFileSync(path.join(this.dir, f), Buffer.from(ev.data, 'base64'));
        this.frames.push({ f, ts: ev.metadata.timestamp ?? Date.now() / 1000 });
      }
      void this.cdp.send('Page.screencastFrameAck', { sessionId: ev.sessionId }).catch(() => undefined);
    });
  }

  async start(seg: string): Promise<void> {
    this.dir = path.join(this.root, seg);
    fs.rmSync(this.dir, { recursive: true, force: true });
    fs.mkdirSync(this.dir, { recursive: true });
    this.frames = [];
    this.n = 0;
    await this.cdp.send('Page.startScreencast', { format: 'jpeg', quality: 95, maxWidth: 1920, maxHeight: 1200, everyNthFrame: 1 });
    // a tiny repaint so the first frame arrives immediately
    await this.page.evaluate(() => document.body.style.setProperty('outline', '0 solid transparent'));
  }

  async stop(): Promise<void> {
    await this.page.waitForTimeout(60);
    await this.cdp.send('Page.stopScreencast');
    fs.writeFileSync(path.join(this.dir, 'frames.json'), JSON.stringify({ frames: this.frames, end: Date.now() / 1000 }, null, 0));
    this.dir = '';
  }
}

async function caption(page: Page, text: string | null): Promise<void> {
  await page.evaluate((txt) => {
    document.getElementById('rec-caption')?.remove();
    if (!txt) return;
    const c = document.createElement('div');
    c.id = 'rec-caption';
    c.textContent = txt;
    Object.assign(c.style, {
      position: 'fixed', left: '50%', bottom: '28px', transform: 'translateX(-50%)', zIndex: '2147483600',
      background: '#141417', color: '#fff', font: '600 17px "IBM Plex Sans", sans-serif', padding: '10px 18px',
      borderRadius: '999px', boxShadow: '0 6px 24px rgba(0,0,0,.25)', whiteSpace: 'nowrap',
    });
    document.body.appendChild(c);
  }, text);
}

for (const lang of ['ru', 'en'] as const) {
  test(`record ${lang}`, async ({ browser }) => {
    const t = DICT[lang];
    const { ctx, page } = await newPage(browser, { width: 1280, height: 800, scale: 1.5, cursor: true });
    await onboard(page, lang);
    await page.addStyleTag({ content: '.proto-fab{opacity:.85}' });
    const rec = new Recorder(page, path.join(REC, lang));
    await rec.init();
    await page.mouse.move(640, 420);
    const glide = async (l: Locator, wait = 160): Promise<void> => {
      await l.scrollIntoViewIfNeeded();
      const b = await l.boundingBox();
      if (!b) throw new Error('no box');
      await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 18 });
      await page.waitForTimeout(wait);
      await page.mouse.down();
      await page.mouse.up();
    };
    const smoothScroll = async (y: number, ms: number): Promise<void> => {
      await page.evaluate((top) => window.scrollTo({ top, behavior: 'smooth' }), y);
      await page.waitForTimeout(ms);
    };

    // 1. open YapBet → community → browse the feed → open Sprint #42
    await go(page, '/');
    await rec.start('01-browse');
    await page.waitForTimeout(700);
    await glide(page.locator('nav.side').getByRole('link', { name: t === ru ? 'Подливычи' : 'Podlivychi' }));
    await page.waitForTimeout(900);
    await smoothScroll(520, 1300);
    await smoothScroll(1100, 1300);
    await smoothScroll(0, 1000);
    await glide(page.getByRole('link', { name: lang === 'ru' ? 'Оподливимся ли в спринте №42?' : 'Will we soil ourselves in Sprint #42?' }));
    await page.waitForTimeout(800);
    await rec.stop();

    // 2. stake 10 YAP on YES
    await rec.start('02-stake');
    await placeTen(page, lang, (l) => glide(l, 220));
    await page.waitForTimeout(1300);
    await rec.stop();

    // 3. the receipt
    await rec.start('03-receipt');
    await glide(page.locator('a', { hasText: t.market.viewReceipt }).first());
    await page.waitForTimeout(1900);
    await glide(page.locator('dialog[open] .dlg-head button'));
    await page.waitForTimeout(300);
    await rec.stop();

    // 4. demo time: Alex moves the prototype clock past the end of the sprint (the camera stays on Alex's account)
    const capText = lang === 'ru' ? '⏩ Демо-время: конец спринта №42 · итог подводит Иван Петрович' : '⏩ Demo time: end of Sprint #42 · Ivan Petrovich resolves';
    await rec.start('04-resolve');
    await caption(page, capText);
    await openProto(page);
    const dlg = page.locator('dialog[open]');
    await glide(dlg.getByRole('button', { name: t.proto.threeDays, exact: true }), 90);
    await glide(dlg.getByRole('button', { name: t.proto.threeDays, exact: true }), 90);
    await glide(page.locator('dialog[open] .dlg-head button'), 90);
    await page.waitForTimeout(500);
    await rec.stop();

    // Off camera: the resolver proposes YES on his own account. Not recorded because it is another person's
    // screen (his balance is not Alex's); nothing in Alex's state is edited.
    await caption(page, null);
    await page.evaluate(() => { (window as unknown as { __paused: boolean }).__paused = true; });
    await actAs(page, 'u-petrovich');
    await page.locator('#ev-label').fill(lang === 'ru' ? 'Доска спринта: 3 задачи уехали в №43' : 'Sprint board: 3 tasks moved to #43');
    await page.getByRole('button', { name: `+ ${t.resolve.addEvidence}` }).click();
    await page.getByRole('button', { name: t.resolve.submit, exact: true }).click();
    await actAs(page, 'u-me');
    await page.evaluate(() => { window.scrollTo(0, 0); (window as unknown as { __paused: boolean }).__paused = false; });

    // 4b. back on Alex's screen: the proposed outcome, then the dispute window is skipped (prototype control)
    await rec.start('04b-proposed');
    await caption(page, capText);
    const skip = page.getByRole('button', { name: `⏩ ${t.resolve.finalizeNow}` });
    await skip.scrollIntoViewIfNeeded();
    await page.evaluate(() => window.scrollBy(0, 120));
    await page.waitForTimeout(1300);
    await glide(skip, 200);
    await caption(page, null);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(300);
    await rec.stop();

    // 5. payout and the updated balance
    await rec.start('05-payout');
    const got = page.getByText(t.settlement.youGot(t.yap(15_000_000)));
    await expect(got).toBeVisible();
    const top = await got.evaluate((el) => el.getBoundingClientRect().top + window.scrollY - 260);
    await page.waitForTimeout(500);
    await smoothScroll(top, 1100);
    await page.waitForTimeout(1500);
    await glide(page.locator('.side-wallet'));
    await page.waitForTimeout(2200);
    await rec.stop();

    // Alex's available balance in the recording follows 420.69 → 410.69 → 425.69 and nothing else.
    const fmt = (v: string): string => (lang === 'ru' ? v.replace('.', ',') : v);
    const seen = await page.evaluate(() => (window as unknown as { __balances: string[] }).__balances);
    expect(seen.map((v) => v.replace(/\s/g, ''))).toEqual(['420.69', '410.69', '425.69'].map(fmt));

    await ctx.close();
  });
}

test('end cards and covers', async ({ browser }) => {
  // Renders docs/media/teaser/src/*.html (static promo layouts that embed the PNG screenshots above).
  const src = path.resolve(import.meta.dirname, '../../docs/media/teaser/src');
  const jobs = JSON.parse(fs.readFileSync(path.join(src, 'renders.json'), 'utf8')) as { html: string; out: string; width: number; height: number; scale: number }[];
  for (const j of jobs) {
    const ctx = await browser.newContext({ viewport: { width: j.width, height: j.height }, deviceScaleFactor: j.scale });
    const page = await ctx.newPage();
    await page.goto(`file://${path.join(src, j.html)}`);
    await page.evaluate(async () => { await document.fonts.ready; });
    await page.waitForTimeout(200);
    const out = path.resolve(src, j.out);
    fs.mkdirSync(path.dirname(out), { recursive: true });
    await page.screenshot({ path: out, type: 'png', fullPage: (j as { full?: boolean }).full ?? false });
    await ctx.close();
  }
});
