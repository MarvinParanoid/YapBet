import { en, type Dict } from './en';
import { ru } from './ru';
import type { Lang } from '../state/types';

/** Pseudo-localisation for layout testing: pads every string by ~40 % with visible brackets. */
function expand(v: unknown): unknown {
  if (typeof v === 'string') {
    // breakable padding (real long strings contain spaces too)
    const pad = ' ·'.repeat(Math.max(1, Math.round(v.length * 0.2)));
    return `⟦${v}${pad}⟧`;
  }
  if (typeof v === 'function') {
    return (...args: unknown[]) => expand((v as (...a: unknown[]) => unknown)(...args));
  }
  if (v && typeof v === 'object') {
    return Object.fromEntries(Object.entries(v as Record<string, unknown>).map(([k, x]) => [k, expand(x)]));
  }
  return v;
}

const cache = new Map<string, Dict>();

export function dictFor(lang: Lang, pseudoLong: boolean): Dict {
  const key = `${lang}:${pseudoLong}`;
  const hit = cache.get(key);
  if (hit) return hit;
  const base = lang === 'ru' ? ru : en;
  const d = pseudoLong ? (expand(base) as Dict) : base;
  cache.set(key, d);
  return d;
}

export type { Dict };
