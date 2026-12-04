/**
 * YAP amounts. The API sends yip as decimal strings (1 YAP = 1 000 000 yip, api.md §1.3); the client keeps them as
 * `bigint` and never uses floating point on money (frontend-integration FE-7). Ported from demo/src/state/money.ts.
 */
export const YIP_PER_YAP = 1_000_000n;
export const U64_MAX = 18_446_744_073_709_551_615n;

/** Wire string → bigint; throws on anything that is not a canonical (signed) decimal. */
export function yip(s: string): bigint {
  if (!/^-?(0|[1-9]\d*)$/.test(s) || s === '-0') throw new Error(`bad yip amount ${JSON.stringify(s)}`);
  return BigInt(s);
}

/** Exact decimal input ("12,5" / "12.5") → yip string; more than 6 decimals, signs or junk → null. */
export function parseYap(input: string): string | null {
  const s = input.trim().replace(/\s/g, '').replace(',', '.');
  const m = /^(\d{1,14})(?:\.(\d{0,6}))?$/.exec(s);
  if (!m) return null;
  const v = BigInt(m[1] as string) * YIP_PER_YAP + BigInt((m[2] ?? '').padEnd(6, '0') || '0');
  return v > U64_MAX ? null : v.toString();
}

function decimalSeparator(locale: string): string {
  return new Intl.NumberFormat(locale).format(1.5).charAt(1);
}

/** yip (string or bigint) → "420.69" (up to 6 decimals, trailing zeros trimmed, locale separators). Exact. */
export function fmtYapNumber(v: string | bigint, locale: string): string {
  const n = typeof v === 'bigint' ? v : yip(v);
  const neg = n < 0n;
  const abs = neg ? -n : n;
  const whole = abs / YIP_PER_YAP;
  const frac = (abs % YIP_PER_YAP).toString().padStart(6, '0').replace(/0+$/, '');
  const grouped = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(whole);
  return `${neg ? '−' : ''}${grouped}${frac ? decimalSeparator(locale) + frac : ''}`;
}

export function fmtYapSigned(v: string | bigint, locale: string): string {
  const n = typeof v === 'bigint' ? v : yip(v);
  const s = fmtYapNumber(n < 0n ? -n : n, locale);
  return n > 0n ? `+${s}` : n < 0n ? `−${s}` : s;
}

/** Rational {num, den} → percent string with one decimal at most, exact integer arithmetic. */
export function ratioToPercent(r: { num: number; den: number }): number {
  return Math.round((r.num * 1000) / r.den) / 10;
}

/** Multiplier "1.83×" from a Rational, two decimals, exact rounding half up on integers. */
export function fmtMultiplier(r: { num: number; den: number }, locale: string): string {
  const n = BigInt(r.num);
  const d = BigInt(r.den);
  const hundredths = (n * 100n * 2n + d) / (d * 2n);
  return `${fmtYapNumber(hundredths * 10_000n, locale)}×`;
}

/** Signed rational {num, den} → decimal text with `digits` places, exact integer arithmetic, half away from zero (board "versus the group"). */
export function fmtSignedRational(r: { num: number; den: number }, locale: string, digits = 3): string {
  const scale = 10n ** BigInt(digits);
  const n = BigInt(r.num);
  const d = BigInt(r.den);
  const neg = n < 0n;
  const abs = neg ? -n : n;
  const q = (abs * scale * 2n + d) / (d * 2n);
  const whole = q / scale;
  const frac = (q % scale).toString().padStart(digits, '0');
  const sep = decimalSeparator(locale);
  return `${q === 0n ? '' : neg ? '−' : '+'}${whole}${sep}${frac}`;
}

/** The API's `mean_display` uses "." as separator; the client localises it. */
export function localiseDecimal(s: string, locale: string): string {
  return s.replace('.', decimalSeparator(locale));
}
