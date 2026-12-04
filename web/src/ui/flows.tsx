import { useState, type FormEvent, type ReactNode } from 'react';
import { ApiError, type Schemas } from '../api/client';
import { useOp } from '../api/ops';
import { useI18n } from '../i18n';
import { Dialog, ErrorNote } from './components';
import { useErrorText } from './useErrorText';

/** A one-button action with its own error line; `confirm` asks first (destructive actions). */
export function ConfirmButton({ label, onRun, pending, error, danger = false, primary = false }: { label: string; onRun: () => void; pending: boolean; error: unknown; danger?: boolean; primary?: boolean }) {
  const err = useErrorText();
  return (
    <div className="stack-sm">
      {error ? <ErrorNote text={err(error)} /> : null}
      <button type="button" className={`btn ${danger ? 'danger' : primary ? 'primary' : ''}`} disabled={pending} onClick={onRun}>{pending ? '…' : label}</button>
    </div>
  );
}

/** Reason (and optional extra fields) -> submit. Used for cancel, disagree, remove, decide, etc. */
export function ReasonForm({ title, label, cta, onSubmit, pending, error, children, maxLength = 500, danger = false }: {
  title?: string; label: string; cta: string; onSubmit: (reason: string) => void; pending: boolean; error: unknown; children?: ReactNode; maxLength?: number; danger?: boolean;
}) {
  const err = useErrorText();
  const [text, setText] = useState('');
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    if (text.trim()) onSubmit(text.trim());
  };
  return (
    <form className="card stack-sm" onSubmit={submit}>
      {title && <h2>{title}</h2>}
      {children}
      <div className="field"><label htmlFor={`rf-${label}`}>{label}</label><textarea id={`rf-${label}`} maxLength={maxLength} value={text} onChange={(e) => setText(e.target.value)} /></div>
      {error ? <ErrorNote text={err(error)} /> : null}
      <button className={`btn ${danger ? 'danger' : 'primary'}`} type="submit" disabled={pending || !text.trim()}>{pending ? '…' : cta}</button>
    </form>
  );
}

const CATEGORIES: Schemas['ReportCategory'][] = ['PROHIBITED_TOPIC', 'HARASSMENT', 'SPAM', 'MISLEADING_RULES', 'PERSONAL_DATA', 'OTHER'];

/** reportContent for a market, challenge or comment (community admins or staff handle it). */
export function ReportButton({ cid, type, id }: { cid: string; type: Schemas['ReportTarget']['type']; id: string }) {
  const { t } = useI18n();
  const err = useErrorText();
  const [open, setOpen] = useState(false);
  const [category, setCategory] = useState<Schemas['ReportCategory']>('OTHER');
  const [text, setText] = useState('');
  const [sent, setSent] = useState(false);
  const report = useOp<void>(() => ({ path: '/communities/{community_id}/reports', pathParams: { community_id: cid }, body: { target: { type, id }, category, ...(text.trim() ? { text: text.trim() } : {}) } }), () => [], () => setSent(true));
  return (
    <>
      <button type="button" className="btn small ghost" onClick={() => { setSent(false); setOpen(true); }}>{t.flows.report}</button>
      <Dialog open={open} onClose={() => setOpen(false)} title={t.flows.report}>
        {sent ? <p role="status">{t.flows.reported}</p> : (
          <form className="stack" onSubmit={(e) => { e.preventDefault(); report.mutate(); }}>
            <div className="field"><label htmlFor="rc">{t.flows.reportCategory}</label>
              <select id="rc" value={category} onChange={(e) => setCategory(e.target.value as typeof category)}>{CATEGORIES.map((c) => <option key={c} value={c}>{t.flows.categories[c]}</option>)}</select></div>
            <div className="field"><label htmlFor="rt">{t.flows.reportText}</label><textarea id="rt" maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} /></div>
            {report.error ? <ErrorNote text={err(report.error)} /> : null}
            <button className="btn primary" type="submit" disabled={report.isPending}>{t.flows.report}</button>
          </form>
        )}
      </Dialog>
    </>
  );
}

export const isCode = (e: unknown, code: string): boolean => e instanceof ApiError && e.code === code;
