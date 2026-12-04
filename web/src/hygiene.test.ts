import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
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
      // the rules page legitimately says "no blockchain record" (SC-4); everything else must avoid these words
      const text = strings(d).join('\n').replace(/Записи в блокчейне нет\./g, '').replace(/There is no blockchain record\./g, '');
      expect(text).not.toMatch(/\b(wallet|address|transaction|blockchain|token|simulat|demo|play money)/i);
      expect(text).not.toMatch(/кошел|блокчейн|транзакц|симуляц|демо/i);
    }
  });
  it('never renders chain identifiers in rows', () => {
    const rendered = src.filter((f) => /\.tsx$/.test(f)).map((f) => readFileSync(f, 'utf8')).join('\n');
    expect(rendered).not.toMatch(/\.(yap_tx_id|cometbft\w*)\b/);
  });
  it('makes no API call for features waiting on unfrozen contracts', () => {
    const hooks = readFileSync(join(root, 'api', 'hooks.ts'), 'utf8') + readFileSync(join(root, 'api', 'auth.tsx'), 'utf8');
    expect(hooks).not.toMatch(/capabilities|leaderboard|results-board|forecasting-board|exclusion|welcome-grant|claimWelcomeGrant/);
  });
});
