import { describe, expect, it } from 'vitest';
import { fmtMultiplier, fmtYapNumber, fmtYapSigned, parseYap, yip } from './money';

describe('money (bigint yip)', () => {
  it('round-trips yip strings and YAP input', () => {
    for (const s of ['0', '1', '999999', '1000000', '25000000', '420690000', '18446744073709551615']) {
      expect(parseYap(fmtYapNumber(s, 'en-GB').replace(/,/g, ''))).toBe(s);
    }
  });
  it('rejects 7 decimals, signs, junk and overflow', () => {
    expect(parseYap('1.0000001')).toBeNull();
    expect(parseYap('-1')).toBeNull();
    expect(parseYap('abc')).toBeNull();
    expect(parseYap('18446744073710')).toBeNull();
    expect(parseYap('')).toBeNull();
  });
  it('accepts comma and trims', () => {
    expect(parseYap(' 12,5 ')).toBe('12500000');
    expect(parseYap('0.000001')).toBe('1');
  });
  it('formats the u64 edge exactly', () => {
    expect(fmtYapNumber('18446744073709551615', 'en-GB')).toBe('18,446,744,073,709.551615');
  });
  it('uses locale separators', () => {
    expect(fmtYapNumber('1500000', 'ru-RU')).toBe('1,5');
    expect(fmtYapNumber('1500000', 'en-GB')).toBe('1.5');
  });
  it('signs', () => {
    expect(fmtYapSigned('-2500000', 'en-GB')).toBe('−2.5');
    expect(fmtYapSigned('2500000', 'en-GB')).toBe('+2.5');
    expect(fmtYapSigned('0', 'en-GB')).toBe('0');
  });
  it('rejects non-canonical wire strings', () => {
    expect(() => yip('01')).toThrow();
    expect(() => yip('-0')).toThrow();
    expect(() => yip('1.5')).toThrow();
  });
  it('multiplier rounds half up on integers', () => {
    expect(fmtMultiplier({ num: 11, den: 6 }, 'en-GB')).toBe('1.83×');
    expect(fmtMultiplier({ num: 2, den: 1 }, 'en-GB')).toBe('2×');
  });
});
