import { createContext, useContext } from 'react';
import { en, type Dict } from './en';
import { ru } from './ru';
import { localeOf, type Lang } from '../lib/format';
import { fmtYapNumber } from '../lib/money';

/** Pseudo-localisation for layout tests (?pseudo=1): pads every string by ~40 % with visible brackets. */
function expand(v: unknown): unknown {
  if (typeof v === 'string') return `⟦${v}${' ·'.repeat(Math.max(1, Math.round(v.length * 0.2)))}⟧`;
  if (typeof v === 'function') return (...a: unknown[]) => expand((v as (...x: unknown[]) => unknown)(...a));
  if (Array.isArray(v)) return v.map(expand);
  if (v && typeof v === 'object') return Object.fromEntries(Object.entries(v as Record<string, unknown>).map(([k, x]) => [k, expand(x)]));
  return v;
}

const cache = new Map<string, Dict>();
export function dictFor(lang: Lang, pseudoLong = false): Dict {
  const key = `${lang}:${pseudoLong}`;
  const hit = cache.get(key);
  if (hit) return hit;
  const base = lang === 'ru' ? ru : en;
  const d = pseudoLong ? (expand(base) as Dict) : base;
  cache.set(key, d);
  return d;
}

export type I18n = { lang: Lang; t: Dict; setLang: (l: Lang) => void; yap: (v: string | bigint) => string };
export const I18nContext = createContext<I18n>({ lang: 'en', t: en, setLang: () => {}, yap: (v) => fmtYapNumber(v, 'en-GB') });
export const useI18n = (): I18n => useContext(I18nContext);

export function makeYap(lang: Lang): (v: string | bigint) => string {
  const loc = localeOf(lang);
  return (v) => fmtYapNumber(v, loc);
}

const YIP_PARAMS = new Set(['min_stake', 'stake_cap', 'max_additional_stake', 'available', 'fee', 'remaining']);

/** errors.<CODE> with params interpolated; yip params are formatted as exact YAP. Unknown codes use errors.UNKNOWN. */
export function errorText(t: Dict, lang: Lang, code: string, params: Record<string, unknown>, requestId?: string | null): string {
  const reason = params['reason'];
  const tpl = (typeof reason === 'string' ? t.errorReasons[`${code}:${reason}`] : undefined) ?? t.errors[code] ?? t.errors['UNKNOWN'] ?? code;
  const loc = localeOf(lang);
  return tpl.replace(/\{(\w+)\}/g, (_m, k: string) => {
    if (k === 'request_id') return requestId ?? '';
    const v = params[k];
    if (v === undefined || v === null) return '';
    if (YIP_PARAMS.has(k) && typeof v === 'string' && /^\d+$/.test(v)) return fmtYapNumber(v, loc);
    return String(v);
  });
}

export type { Dict };
