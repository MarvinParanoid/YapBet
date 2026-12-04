import { useEffect, useId, useRef, type ReactNode } from 'react';
import type { Schemas } from '../api/client';
import { useI18n } from '../i18n';
import { ratioToPercent } from '../lib/money';

/** Reused from demo/src/ui/components.tsx, re-tokened (dark/acid) and fed from API payloads instead of the seed. */
type MemberRef = Schemas['MemberRef'];

export function Logo({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <path d="M4 6a3 3 0 0 1 3-3h18a3 3 0 0 1 3 3v14a3 3 0 0 1-3 3H14l-6 6v-6H7a3 3 0 0 1-3-3z" fill="var(--surface)" stroke="var(--line-2)" strokeWidth="2" />
      <path d="M6 5h11L9 21H7a1 1 0 0 1-1-1z" fill="var(--acid)" />
      <path d="M19 5h6a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H11z" fill="var(--no)" />
    </svg>
  );
}

export function YapCoin({ size = 16 }: { size?: number }) {
  return (
    <svg className="yap-coin" width={size} height={size} viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <circle cx="8" cy="8" r="6.9" fill="var(--surface-2)" stroke="var(--line-2)" strokeWidth="1.5" />
      <path d="M5.3 4.6 8 8.1" stroke="var(--acid)" strokeWidth="1.9" strokeLinecap="round" />
      <path d="M10.7 4.6 8 8.1" stroke="var(--no)" strokeWidth="1.9" strokeLinecap="round" />
      <path d="M8 8.1v3.4" stroke="var(--text)" strokeWidth="1.9" strokeLinecap="round" />
    </svg>
  );
}

export function Avatar({ m, size }: { m: MemberRef | null; size?: 'lg' | 'sm' }) {
  if (!m) return <span className={`avatar anon ${size ?? ''}`} aria-hidden="true">?</span>;
  const initials = m.display_name
    .split(/\s+/)
    .map((x) => x[0] ?? '')
    .slice(0, 2)
    .join('');
  return (
    <span className={`avatar ${size ?? ''}`} style={{ ['--h' as string]: m.avatar_hue }} aria-hidden="true">
      {initials}
    </span>
  );
}

export function Who({ m }: { m: MemberRef }) {
  const { t } = useI18n();
  return (
    <span className="who">
      <Avatar m={m} />
      <span>
        {m.display_name}
        {m.is_me ? <span className="muted"> ({t.common.you})</span> : null}
      </span>
    </span>
  );
}

export function CommunityBadge({ name, hue, size }: { name: string; hue: number; size?: 'lg' | 'sm' }) {
  const words = name.split(/\s+/).filter((w) => /^[\p{L}\p{N}]/u.test(w));
  const initials = (words.length > 1 ? words.slice(0, 2).map((w) => w[0]) : [name[0], name[1]]).join('').toUpperCase();
  return (
    <span className={`cbadge ${size ?? ''}`} style={{ ['--h' as string]: hue }} aria-hidden="true">
      {initials}
    </span>
  );
}

/** Stable hue from an id (communities carry none in the API). */
export function hueOf(id: string): number {
  let h = 0;
  for (const c of id) h = (h * 31 + c.charCodeAt(0)) % 360;
  return h;
}

/** An amount in YAP (wire yip string), shown exactly. */
export function Yap({ v, signed = false, coin = true }: { v: string; signed?: boolean; coin?: boolean }) {
  const { yap, t } = useI18n();
  const neg = v.startsWith('-');
  const abs = neg ? v.slice(1) : v;
  const sign = neg ? '−' : signed && v !== '0' ? '+' : '';
  return (
    <span className="num yap-amt">
      {coin && <YapCoin />}
      <span>
        {sign}
        {t.common.yap(yap(abs))}
      </span>
    </span>
  );
}

export function Stamp({ kind, children }: { kind: 'yes' | 'no' | 'void' | 'plain'; children: ReactNode }) {
  return <span className={`stamp ${kind === 'plain' ? '' : kind}`}>{children}</span>;
}

export function Pill({ tone = '', children }: { tone?: '' | 'warn' | 'void' | 'acid'; children: ReactNode }) {
  return <span className={`pill ${tone}`}>{children}</span>;
}

/** Pool split bar; money, not a probability. The caret marks the group forecast when present. */
export function SplitBar({ yesPct, forecast, label }: { yesPct: number | null; forecast: number | null; label: string }) {
  return (
    <div className="split" role="img" aria-label={label}>
      {yesPct !== null && (
        <>
          <span className="y" style={{ width: `${yesPct}%` }} />
          <span className="n" style={{ width: `${100 - yesPct}%` }} />
        </>
      )}
      {forecast !== null && <span className="caret" style={{ left: `${forecast}%` }} />}
    </div>
  );
}
export { ratioToPercent };

export function Empty({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <p>{children}</p>
      {action}
    </div>
  );
}

export function Skeleton({ lines = 3 }: { lines?: number }) {
  const { t } = useI18n();
  return (
    <div className="stack-sm" aria-busy="true" aria-live="polite">
      <span className="sr-only">{t.app.loading}</span>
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

export function Dialog({ open, onClose, title, children }: { open: boolean; onClose: () => void; title: string; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const { t } = useI18n();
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
    <dialog ref={ref} aria-labelledby={titleId} onCancel={(e) => { e.preventDefault(); onClose(); }} onClose={onClose}>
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

/** Inline error from an ApiError. */
export function ErrorNote({ text, onRetry }: { text: string; onRetry?: () => void }) {
  const { t } = useI18n();
  return (
    <div className="note err" role="alert">
      <span>{text}</span>
      {onRetry && (
        <button type="button" className="btn small" onClick={onRetry}>
          {t.common.retry}
        </button>
      )}
    </div>
  );
}
