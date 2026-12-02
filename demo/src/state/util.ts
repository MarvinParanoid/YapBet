import type { Lang, Text } from './types';

export const MIN = 60_000;
export const HOUR = 60 * MIN;
export const DAY = 24 * HOUR;

/** Prototype "today": Monday 7 December 2026, 10:00 local time. Fixed so the demo is reproducible. */
export const DEMO_START = new Date(2026, 11, 7, 10, 0, 0).getTime();
export const SEASON_START = new Date(2026, 9, 1).getTime();

export function tx(text: Text, lang: Lang): string {
  return typeof text === 'string' ? text : text[lang];
}

/**
 * MOCK digest for display only. FNV-1a based, NOT cryptographic, NOT a commitment format.
 * Real receipt and log formats are M0.5 work (SHA-256 tagged hashes, Ed25519 signatures, JCS).
 */
export function mockHash(input: string): string {
  let out = '';
  for (let round = 0; round < 8; round++) {
    let h = 0x811c9dc5 ^ round;
    for (let i = 0; i < input.length; i++) {
      h ^= input.charCodeAt(i);
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    out += h.toString(16).padStart(8, '0');
  }
  return out;
}

/** Deterministic PRNG (mulberry32) for seed data. */
export function prng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function sum(values: Iterable<number>): number {
  let s = 0;
  for (const v of values) s += v;
  return s;
}

/** Simple, deliberately incomplete keyword screen for prohibited personal topics (mock of D6 checks). */
const PROHIBITED = [
  'pregnan', 'divorce', 'break up', 'breakup', 'fired', 'lose weight', 'weight', 'diagnos', 'illness', 'sick',
  'salary', 'debt', 'religion', 'sexual', 'dating', 'cheat on', 'death', 'die ',
  'беремен', 'развод', 'расстан', 'уволят', 'похуде', 'вес ', 'диагноз', 'болезн', 'болеет', 'зарплат', 'долг',
  'религи', 'встречается', 'измен', 'умрёт', 'умрет', 'смерт',
];

export function looksProhibited(text: string): boolean {
  const s = ` ${text.toLowerCase()} `;
  return PROHIBITED.some((k) => s.includes(k));
}
