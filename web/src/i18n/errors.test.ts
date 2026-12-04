import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { parse } from 'yaml';
import { describe, expect, it } from 'vitest';
import { dictFor, errorText } from './index';
import { en } from './en';
import { ru } from './ru';

function codesOf(x: unknown, out: Set<string>): void {
  if (Array.isArray(x)) x.forEach((v) => codesOf(v, out));
  else if (x && typeof x === 'object') {
    const o = x as Record<string, unknown>;
    const code = (o['properties'] as Record<string, { enum?: string[] }> | undefined)?.['code']?.enum;
    if (code) code.forEach((c) => out.add(c));
    Object.values(o).forEach((v) => codesOf(v, out));
  }
}

describe('T-API-06: every OpenAPI error code has an EN and RU string', () => {
  const spec = parse(readFileSync(resolve(__dirname, '../../../docs/spec/openapi/yapbet-api.yaml'), 'utf8'));
  const codes = new Set<string>();
  codesOf(spec, codes);
  it('finds the codes', () => expect(codes.size).toBeGreaterThan(60));
  it.each([['en', en], ['ru', ru]] as const)('%s covers all codes', (_n, d) => {
    const missing = [...codes].filter((c) => !d.errors[c]);
    expect(missing).toEqual([]);
  });
  it('EN and RU have the same keys everywhere', () => {
    const keys = (o: unknown, p = ''): string[] =>
      o && typeof o === 'object' && !Array.isArray(o) ? Object.entries(o).flatMap(([k, v]) => keys(v, `${p}${k}.`)) : [p];
    expect(keys(ru).sort()).toEqual(keys(en).sort());
  });
});

describe('errorText', () => {
  it('formats yip params as exact YAP and falls back to UNKNOWN', () => {
    expect(errorText(en, 'en', 'BELOW_MIN_STAKE', { min_stake: '10000' })).toBe('The smallest stake here is 0.01 YAP.');
    expect(errorText(ru, 'ru', 'INSUFFICIENT_BALANCE', { available: '1500000' })).toContain('1,5');
    expect(errorText(en, 'en', 'NOPE', {}, 'req-1')).toContain('req-1');
  });
  it('pseudo-locale expands strings', () => {
    expect(dictFor('en', true).auth.send.startsWith('⟦')).toBe(true);
  });
});
