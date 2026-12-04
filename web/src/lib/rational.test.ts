import { describe, expect, it } from 'vitest';
import { fmtSignedRational, localiseDecimal } from './money';

describe('board number formats', () => {
  it('formats a signed rational exactly, half away from zero, with the locale separator', () => {
    expect(fmtSignedRational({ num: -1, den: 8 }, 'en-GB')).toBe('−0.125');
    expect(fmtSignedRational({ num: 1, den: 3 }, 'en-GB')).toBe('+0.333');
    expect(fmtSignedRational({ num: 5, den: 10000 }, 'en-GB')).toBe('+0.001'); // 0.0005 rounds away from zero
    expect(fmtSignedRational({ num: -1, den: 3 }, 'ru-RU')).toBe('−0,333');
  });
  it('a value that rounds to zero carries no sign', () => {
    expect(fmtSignedRational({ num: 1, den: 100000 }, 'en-GB')).toBe('0.000');
    expect(fmtSignedRational({ num: 0, den: 1 }, 'en-GB')).toBe('0.000');
  });
  it('localises the API decimal point', () => {
    expect(localiseDecimal('0.187', 'ru-RU')).toBe('0,187');
    expect(localiseDecimal('0.187', 'en-GB')).toBe('0.187');
  });
});
