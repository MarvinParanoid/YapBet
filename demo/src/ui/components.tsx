import { useEffect, useId, useRef, type ReactNode } from 'react';
import type { Resolution, Side } from '../domain/pool';
import type { MarketStatus } from '../state/logic';
import { useApp } from '../state/store';
import type { Community, Lang, Member, MemberId, Visibility } from '../state/types';
import { fmtNum } from './format';

/** Seeded fictional people may carry a Russian spelling; user-entered names are shown as written. */
export function displayName(m: Member | undefined, lang: Lang): string {
  if (!m) return '?';
  return lang === 'ru' && m.nameRu ? m.nameRu : m.name;
}

/**
 * The YAP coin: a coin whose "Y" is the YapBet argument — a YES arm and a NO arm meeting in one stem.
 * Same strokes and colour tokens as the logo; decorative (the amount always says "YAP" in text).
 */
export function YapCoin({ size = 16, className }: { size?: number; className?: string }) {
  return (
    <svg className={`yap-coin ${className ?? ''}`} width={size} height={size} viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <circle cx="8" cy="8" r="6.9" fill="var(--card)" stroke="var(--ink)" strokeWidth="1.5" />
      <circle cx="8" cy="8" r="4.9" fill="none" stroke="var(--line)" strokeWidth="0.8" />
      <path d="M5.3 4.6 8 8.1" stroke="var(--yes)" strokeWidth="1.9" strokeLinecap="round" />
      <path d="M10.7 4.6 8 8.1" stroke="var(--no)" strokeWidth="1.9" strokeLinecap="round" />
      <path d="M8 8.1v3.4" stroke="var(--ink)" strokeWidth="1.9" strokeLinecap="round" />
    </svg>
  );
}

export function Logo({ size = 28 }: { size?: number }) {
  // A speech bubble split into a YES half and a NO half: every market starts as an argument.
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <path d="M4 6a3 3 0 0 1 3-3h18a3 3 0 0 1 3 3v14a3 3 0 0 1-3 3H14l-6 6v-6H7a3 3 0 0 1-3-3z" fill="var(--card)" stroke="var(--ink)" strokeWidth="2" />
      <path d="M6 5h11L9 21H7a1 1 0 0 1-1-1z" fill="var(--yes)" />
      <path d="M19 5h6a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H11z" fill="var(--no)" />
    </svg>
  );
}

export function Avatar({ id, size }: { id: MemberId | null; size?: 'lg' | 'sm' }) {
  const { s, lang } = useApp();
  if (!id) {
    return <span className={`avatar anon ${size ?? ''}`} aria-hidden="true">?</span>;
  }
  const m = s.members[id];
  const initials = displayName(m, lang).split(/\s+/).map((x) => x[0]).slice(0, 2).join('');
  return (
    <span className={`avatar ${size ?? ''}`} style={{ ['--h' as string]: m?.hue ?? 0 }} aria-hidden="true">
      {initials}
    </span>
  );
}

/** Overlapping faces; never pass members of a names-hidden market. */
export function AvatarStack({ ids, max = 5, size }: { ids: MemberId[]; max?: number; size?: 'sm' }) {
  const shown = ids.slice(0, max);
  return (
    <span className="stackav" aria-hidden="true">
      {shown.map((id) => <Avatar key={id} id={id} size={size} />)}
      {ids.length > max && <span className="more">+{ids.length - max}</span>}
    </span>
  );
}

export function CommunityBadge({ c, size }: { c: Community; size?: 'lg' | 'sm' }) {
  const { tr } = useApp();
  const name = tr(c.name).replace(/[«»"“”]/g, '');
  const words = name.split(/\s+/).filter((w) => /^[\p{L}\p{N}]/u.test(w));
  const initials = (words.length > 1 ? words.slice(0, 2).map((w) => w[0]) : [name[0], name[1]]).join('').toUpperCase();
  return (
    <span className={`cbadge ${size ?? ''}`} style={{ ['--h' as string]: c.hue }} aria-hidden="true">
      {initials}
    </span>
  );
}

export function useName(): (id: MemberId | null | undefined) => string {
  const { s, t, lang } = useApp();
  return (id) => {
    if (!id) return '—';
    const n = s.members[id] ? displayName(s.members[id], lang) : id;
    return id === s.actingAs ? t.common.youName(n) : n;
  };
}

export function Who({ id, showAvatar = true }: { id: MemberId; showAvatar?: boolean }) {
  const name = useName();
  return (
    <span className="who">
      {showAvatar && <Avatar id={id} />}
      <span>{name(id)}</span>
    </span>
  );
}

/** An amount in YAP (n in yip), with the coin. */
export function Yap({ n, signed = false, coin = true }: { n: number; signed?: boolean; coin?: boolean }) {
  const { t } = useApp();
  const sign = signed ? (n > 0 ? '+' : n < 0 ? '−' : '') : n < 0 ? '−' : '';
  return (
    <span className="num yap-amt">
      {coin && <YapCoin />}
      <span>
        {sign}
        {t.yap(Math.abs(n))}
      </span>
    </span>
  );
}

export function sideLabel(t: ReturnType<typeof useApp>['t'], r: Resolution | Side): string {
  if (r === 'yes') return t.common.yes;
  if (r === 'no') return t.common.no;
  if (r === 'CANCELLED') return t.common.cancelled;
  return t.common.invalid;
}

/** Two-ink pool bar. The caret marks the group forecast; the bar itself is money, not a probability. */
export function SplitBar({ yesShare, forecast, label }: { yesShare: number | null; forecast: number | null; label: string }) {
  const y = yesShare === null ? null : Math.round(yesShare * 100);
  return (
    <div className="split" role="img" aria-label={label}>
      {y !== null && (
        <>
          <span className="y" style={{ width: `${y}%` }} />
          <span className="n" style={{ width: `${100 - y}%` }} />
        </>
      )}
      {forecast !== null && <span className="caret" style={{ left: `${forecast}%` }} />}
    </div>
  );
}

export function Stamp({ kind, children }: { kind: 'yes' | 'no' | 'void' | 'plain'; children: ReactNode }) {
  return <span className={`stamp ${kind === 'plain' ? '' : kind}`}>{children}</span>;
}

export function StatusPill({ status }: { status: MarketStatus }) {
  const { t } = useApp();
  const cls = status === 'open' ? '' : status === 'disputed' || status === 'closed' || status === 'proposed' ? 'warn' : status === 'cancelled' ? 'void' : '';
  return <span className={`pill ${cls}`}>{t.status[status]}</span>;
}

export function VisibilityPill({ v }: { v: Visibility }) {
  const { t, s } = useApp();
  if (v === 'open') return <span className="pill">{t.visibility.open}</span>;
  return (
    <span className="pill hidden-mode">
      <svg width="12" height="12" viewBox="0 0 16 16" aria-hidden="true">
        <path d="M1 8s2.5-5 7-5 7 5 7 5-2.5 5-7 5-7-5-7-5z" fill="none" stroke="currentColor" strokeWidth="1.5" />
        <path d="M2 14 14 2" stroke="currentColor" strokeWidth="1.5" />
      </svg>
      {t.visibility.hidden[s.proto.hiddenTerm]}
    </span>
  );
}

export function Empty({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <span className="glyph" aria-hidden="true">¿?</span>
      <p>{children}</p>
      {action}
    </div>
  );
}

export function Skeleton({ lines = 3 }: { lines?: number }) {
  const { t } = useApp();
  return (
    <div className="stack-sm" aria-busy="true" aria-live="polite">
      <span className="sr-only">{t.common.loading}</span>
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className="skeleton" style={{ width: `${90 - i * 12}%` }} />
      ))}
    </div>
  );
}

export function Seg<T extends string>({ value, options, onChange, label }: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={o.value === value} onClick={() => onChange(o.value)}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** Native <dialog> with focus return; falls back to an inline block where showModal is unavailable (tests). */
export function Dialog({ open, onClose, title, children, drawer = false }: { open: boolean; onClose: () => void; title: string; children: ReactNode; drawer?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const { t } = useApp();
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    const opener = document.activeElement as HTMLElement | null;
    if (open && !d.open) {
      if (typeof d.showModal === 'function') d.showModal();
      else d.setAttribute('open', '');
    }
    if (!open && d.open) {
      if (typeof d.close === 'function') d.close();
      else d.removeAttribute('open');
    }
    return () => {
      if (open) opener?.focus?.();
    };
  }, [open]);
  return (
    <dialog ref={ref} className={drawer ? 'drawer' : ''} aria-labelledby={titleId} onCancel={(e) => { e.preventDefault(); onClose(); }} onClose={onClose}>
      {open && (
        <>
          <div className="dlg-head">
            <h2 id={titleId}>{title}</h2>
            <button type="button" className="btn ghost small" onClick={onClose}>
              {t.common.close}
            </button>
          </div>
          <div className="dlg-body">{children}</div>
        </>
      )}
    </dialog>
  );
}

export function Toasts() {
  const { toasts, dismiss, t } = useApp();
  return (
    <div className="toasts" role="status" aria-live="polite">
      {toasts.map((x) => (
        <div key={x.id} className={`toast ${x.kind}`} role={x.kind === 'error' ? 'alert' : undefined}>
          <span style={{ flex: 1 }}>{x.text}</span>
          <button type="button" aria-label={t.common.close} onClick={() => dismiss(x.id)}>
            ×
          </button>
        </div>
      ))}
    </div>
  );
}

export function Num({ n }: { n: number }) {
  const { lang } = useApp();
  return <span className="num">{fmtNum(n, lang)}</span>;
}
