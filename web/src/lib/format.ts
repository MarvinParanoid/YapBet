export type Lang = 'en' | 'ru';

export const localeOf = (lang: Lang): string => (lang === 'ru' ? 'ru-RU' : 'en-GB');

export function fmtDate(ts: number, lang: Lang): string {
  return new Intl.DateTimeFormat(localeOf(lang), {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  }).format(ts);
}

export function fmtDay(ts: number, lang: Lang): string {
  return new Intl.DateTimeFormat(localeOf(lang), { day: 'numeric', month: 'short' }).format(ts);
}

/** Calm relative time ("in 4 days", "2 hours ago"). `now` must be the server-corrected clock. */
export function fmtRel(ts: number, now: number, lang: Lang): string {
  const rtf = new Intl.RelativeTimeFormat(localeOf(lang), { numeric: 'auto' });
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

export const ts = (iso: string): number => Date.parse(iso);

/** For <input type="datetime-local"> (device zone). */
export function toLocalInput(t: number): string {
  const d = new Date(t);
  const pad = (x: number): string => String(x).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** datetime-local value → RFC 3339 UTC string with Z, or null. */
export function fromLocalInput(v: string): string | null {
  const t = new Date(v).getTime();
  return Number.isNaN(t) ? null : new Date(t).toISOString().replace(/\.\d{3}Z$/, 'Z');
}
