/**
 * YAP amounts in the prototype. Every amount in the state is an integer number of **yip** (1 YAP = 1 000 000 yip),
 * the YapChain base unit. The prototype keeps yip as JS numbers because demo totals stay far below 2^53; the
 * production client uses BigInt on yip strings (frontend-integration FE-7). No float arithmetic on money here:
 * parsing and formatting work on decimal strings.
 */
import { mockHash } from './util';

export const YIP_PER_YAP = 1_000_000;

/** Seed helper: whole or fractional YAP written as a decimal literal string, e.g. yap('420.69'). */
export function yap(v: string | number): number {
  const r = parseYap(String(v));
  if (r === null) throw new Error(`bad YAP literal ${v}`);
  return r;
}

/** Exact decimal input ("12,5" / "12.5") → yip. More than 6 decimals, signs or junk → null. */
export function parseYap(input: string): number | null {
  const s = input.trim().replace(/\s/g, '').replace(',', '.');
  const m = /^(\d{1,9})(?:\.(\d{0,6}))?$/.exec(s);
  if (!m) return null;
  const whole = Number(m[1]);
  const frac = Number((m[2] ?? '').padEnd(6, '0') || '0');
  return whole * YIP_PER_YAP + frac;
}

/** yip → "420.69" (up to 6 decimals, trailing zeros trimmed, locale separators). */
export function fmtYapNumber(yip: number, locale: string): string {
  const neg = yip < 0;
  const abs = Math.abs(Math.trunc(yip));
  const whole = Math.floor(abs / YIP_PER_YAP);
  const frac = String(abs % YIP_PER_YAP).padStart(6, '0').replace(/0+$/, '');
  const nf = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  const dec = new Intl.NumberFormat(locale).format(1.5).charAt(1);
  return `${neg ? '−' : ''}${nf.format(whole)}${frac ? dec + frac : ''}`;
}

// ------------------------------------------------------------------------------------------- chain-shaped ids

const CHARSET = 'qpzry9x8gf2tvdw0s3jn54khce6mua7l';
const BECH32M_CONST = 0x2bc830a3;

function polymod(values: number[]): number {
  const GEN = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3];
  let chk = 1;
  for (const v of values) {
    const top = chk >>> 25;
    chk = (((chk & 0x1ffffff) << 5) ^ v) >>> 0;
    for (let i = 0; i < 5; i++) if ((top >>> i) & 1) chk = (chk ^ (GEN[i] ?? 0)) >>> 0;
  }
  return chk;
}

function hrpExpand(hrp: string): number[] {
  const out: number[] = [];
  for (const c of hrp) out.push(c.charCodeAt(0) >>> 5);
  out.push(0);
  for (const c of hrp) out.push(c.charCodeAt(0) & 31);
  return out;
}

function convert8to5(bytes: number[]): number[] {
  let acc = 0;
  let bits = 0;
  const out: number[] = [];
  for (const b of bytes) {
    acc = (acc << 8) | b;
    bits += 8;
    while (bits >= 5) {
      bits -= 5;
      out.push((acc >>> bits) & 31);
    }
    acc &= (1 << bits) - 1;
  }
  if (bits > 0) out.push((acc << (5 - bits)) & 31);
  return out;
}

/**
 * A well-formed YapChain **test-network** address (Bech32m, HRP `tyap`, version 0 + 32-byte account id, per
 * YapChain protocol §5.3) derived from a demo label. The account id is a mock digest: nobody holds its key.
 */
export function demoAddress(label: string): string {
  const hex = mockHash(`addr|${label}`);
  const bytes: number[] = [];
  for (let i = 0; i < 64; i += 2) bytes.push(parseInt(hex.slice(i, i + 2), 16));
  const data = [0, ...convert8to5(bytes)];
  const hrp = 'tyap';
  const pm = polymod([...hrpExpand(hrp), ...data, 0, 0, 0, 0, 0, 0]) ^ BECH32M_CONST;
  const checksum = Array.from({ length: 6 }, (_, i) => (pm >>> (5 * (5 - i))) & 31);
  return `${hrp}1${[...data, ...checksum].map((d) => CHARSET[d]).join('')}`;
}

/** Bech32m checksum check (used by tests and the withdrawal form hint). */
export function isTestnetAddress(addr: string): boolean {
  const a = addr.trim();
  if (a !== a.toLowerCase() || !a.startsWith('tyap1')) return false;
  const data: number[] = [];
  for (const c of a.slice(5)) {
    const d = CHARSET.indexOf(c);
    if (d < 0) return false;
    data.push(d);
  }
  return data.length === 59 && polymod([...hrpExpand('tyap'), ...data]) === BECH32M_CONST;
}

/** Mock YapChain transaction ids: yap_tx_id 64 lower-case hex; cometbft_tx_hash 64 upper-case hex (display). */
export function demoTxIds(label: string): { yapTxId: string; cometbftHash: string } {
  return { yapTxId: mockHash(`yaptx|${label}`), cometbftHash: mockHash(`cmt|${label}`).toUpperCase() };
}

/** Deposit code: 10 random bytes, base32 (16 characters), never derived from identity (YapChain-first §4.3). */
export function demoDepositCode(label: string): string {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  const hex = mockHash(`code|${label}`);
  let out = '';
  for (let i = 0; i < 16; i++) out += alphabet[parseInt(hex.slice(i * 2, i * 2 + 2), 16) % 32];
  return out;
}

export const NETWORK_FEE = 1_000; // 0.001 YAP, min_fee at the pinned interface
export const ACCOUNT_CREATION_FEE = 1_000_000; // 1 YAP, burned, only for a never-funded address
export const MIN_DEPOSIT = 10_000; // 0.01 YAP
export const WELCOME_GRANT = 100 * YIP_PER_YAP;
