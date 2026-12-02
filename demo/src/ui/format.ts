import type { Lang } from '../state/types';
import { fmtYapNumber } from '../state/money';

const locale = (lang: Lang): string => (lang === 'ru' ? 'ru-RU' : 'en-GB');

export function fmtDate(ts: number, lang: Lang): string {
  return new Intl.DateTimeFormat(locale(lang), { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }).format(ts);
}

export function fmtDay(ts: number, lang: Lang): string {
  return new Intl.DateTimeFormat(locale(lang), { day: 'numeric', month: 'short' }).format(ts);
}

export function fmtTime(ts: number, lang: Lang): string {
  return new Intl.DateTimeFormat(locale(lang), { hour: '2-digit', minute: '2-digit' }).format(ts);
}

/** Calm relative time ("in 4 days", "2 hours ago"). No ticking countdowns (UX rule 5). */
export function fmtRel(ts: number, now: number, lang: Lang): string {
  const rtf = new Intl.RelativeTimeFormat(locale(lang), { numeric: 'auto' });
  const diff = ts - now;
  const abs = Math.abs(diff);
  const min = 60_000;
  const hour = 60 * min;
  const day = 24 * hour;
  if (abs < hour) return rtf.format(Math.round(diff / min), 'minute');
  if (abs < day) return rtf.format(Math.round(diff / hour), 'hour');
  if (abs < 14 * day) return rtf.format(Math.round(diff / day), 'day');
  return fmtDay(ts, lang);
}

export function fmtNum(n: number, lang: Lang): string {
  return new Intl.NumberFormat(locale(lang)).format(n);
}

export function fmtSigned(n: number, lang: Lang): string {
  const s = fmtNum(Math.abs(n), lang);
  return n > 0 ? `+${s}` : n < 0 ? `−${s}` : s;
}

export function fmtDec(n: number, digits: number, lang: Lang): string {
  return new Intl.NumberFormat(locale(lang), { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(n);
}

/** For <input type="datetime-local">. */
export function toLocalInput(ts: number): string {
  const d = new Date(ts);
  const pad = (x: number): string => String(x).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fromLocalInput(v: string): number {
  const t = new Date(v).getTime();
  return Number.isNaN(t) ? 0 : t;
}

/** yip → localised YAP number without the unit ("420.69"; ru: "420,69"). Exact, no float arithmetic. */
export function fmtYap(yip: number, lang: Lang): string {
  return fmtYapNumber(yip, locale(lang));
}

export function fmtYapSigned(yip: number, lang: Lang): string {
  const s = fmtYapNumber(Math.abs(yip), locale(lang));
  return yip > 0 ? `+${s}` : yip < 0 ? `−${s}` : s;
}
