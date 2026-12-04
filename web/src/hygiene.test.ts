import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { features } from './features';
import { en } from './i18n/en';
import { ru } from './i18n/ru';

const root = resolve(__dirname);
function files(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const p = join(dir, f);
    return statSync(p).isDirectory() ? files(p) : [p];
  });
}
const src = files(root).filter((f) => /\.(ts|tsx|css)$/.test(f) && !f.endsWith('schema.ts') && !f.endsWith('.test.ts') && !f.endsWith('.test.tsx'));

describe('copy and wire hygiene (SC-1, SC-2, must-not-reuse list)', () => {
  it('ships no fabricated chain artefacts', () => {
    const bad = /demoAddress|demoTxIds|demoDepositCode|isTestnetAddress|tyap1|CometBFT|block height|reserve address/i;
    expect(src.filter((f) => bad.test(readFileSync(f, 'utf8')))).toEqual([]);
  });
  it('the dictionaries use no chain vocabulary in ordinary copy', () => {
    const strings = (o: unknown): string[] =>
      typeof o === 'string' ? [o] : Array.isArray(o) ? o.flatMap(strings) : o && typeof o === 'object' ? Object.values(o).flatMap(strings) : typeof o === 'function' ? strings((o as (...a: string[]) => unknown)('x', 'y')) : [];
    for (const d of [en, ru]) {
      // the rules page and the `disclosure` section legitimately say what the currency is NOT backed by (SC-4); the rest must avoid these words
      const ordinary = Object.fromEntries(Object.entries(d).filter(([k]) => k !== 'disclosure'));
      const text = strings(ordinary).join('\n').replace(/Записи в блокчейне нет\./g, '').replace(/There is no blockchain record\./g, '');
      expect(text).not.toMatch(/\b(wallet|address|transaction|blockchain|token|simulat|demo|play money)/i);
      expect(text).not.toMatch(/кошел|блокчейн|транзакц|симуляц|демо/i);
    }
  });
  it('the disclosure never claims chain backing for the internal currency, and never uses the other chain words', () => {
    const strings = (o: unknown): string[] =>
      typeof o === 'string' ? [o] : Array.isArray(o) ? o.flatMap(strings) : o && typeof o === 'object' ? Object.values(o).flatMap(strings) : typeof o === 'function' ? strings((o as (...a: string[]) => unknown)('Name', 'SYM')) : [];
    for (const d of [en, ru]) {
      const internal = [d.disclosure.internalWhat('Name', 'SYM'), d.disclosure.internalKeeper, d.disclosure.techBacked, d.disclosure.techReceiptsNone].join('\n');
      for (const m of internal.matchAll(/YapChain/gi)) expect(internal.slice(Math.max(0, m.index - 30), m.index + 10)).toMatch(/not native|не нативный/); // only to deny it
      expect(strings(d.disclosure).join('\n')).not.toMatch(/\b(wallet|address|transaction|token|simulat|demo|play money)/i);
      expect(strings(d.disclosure).join('\n')).not.toMatch(/кошел|транзакц|симуляц|демо/i);
    }
    // every English sentence that names a blockchain says it is not one
    for (const s of strings(en.disclosure).join(' ').split(/(?<=\.)\s/)) if (/blockchain/i.test(s) && !/\b(Backed by a blockchain|backed by YAP held on YapChain)\b/.test(s)) expect(s).toMatch(/\b(not|no)\b/i);
  });
  it('never renders chain identifiers in rows', () => {
    const rendered = src.filter((f) => /\.tsx$/.test(f)).map((f) => readFileSync(f, 'utf8')).join('\n');
    expect(rendered).not.toMatch(/\.(yap_tx_id|cometbft\w*)\b/);
  });
  it('makes no API call for the one feature still waiting (receipts)', () => {
    const hooks = readFileSync(join(root, 'api', 'hooks.ts'), 'utf8') + readFileSync(join(root, 'api', 'auth.tsx'), 'utf8');
    expect(hooks).not.toMatch(/receipts\b(?!['"]\])|listMyAccountReceipts/);
    expect(Object.values(features).every((v) => v === false)).toBe(true);
  });
  it('the removed placeholder flags are gone from the source', () => {
    const rendered = src.map((f) => readFileSync(f, 'utf8')).join('\n');
    expect(rendered).not.toMatch(/features\.(capabilities|leaderboard|exclusions|consentDraft|welcomeGrant)/);
    expect(Object.keys(features)).toEqual(['receipts']);
  });
});
