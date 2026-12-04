import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { useAuth } from '../api/auth';
import { client, unwrapData, type Schemas } from '../api/client';
import { keys } from '../api/hooks';
import { useOp } from '../api/ops';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { ErrorNote, Pill, Skeleton } from '../ui/components';
import { ConfirmButton } from '../ui/flows';
import { Link } from '../ui/router';
import { useErrorText } from '../ui/useErrorText';

const SESSIONS = ['sessions'] as const;

export function Account() {
  const { t, lang, setLang } = useI18n();
  const { session, signOut } = useAuth();
  const [busy, setBusy] = useState(false);
  const me = session?.user;
  return (
    <div className="stack">
      <h1>{t.nav.account}</h1>
      <section className="card stack-sm">
        <dl className="facts">
          <dt>{t.auth.displayName}</dt><dd>{me?.display_name}</dd>
          <dt>{t.auth.email}</dt><dd className="num">{me?.email}</dd>
          <dt>{t.nav.language}</dt><dd><button className="btn small" onClick={() => setLang(lang === 'en' ? 'ru' : 'en')}>{lang === 'en' ? 'Русский' : 'English'}</button></dd>
        </dl>
      </section>
      <EmailChange pending={me?.pending_email_change} />
      <Sessions />
      <div className="row">
        <Link to="/rules" className="btn">{t.nav.rules}</Link>
        <button className="btn danger" disabled={busy} onClick={() => { setBusy(true); void signOut().finally(() => setBusy(false)); }}>{t.nav.signOut}</button>
      </div>
    </div>
  );
}

function Sessions() {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const { signOut } = useAuth();
  const q = useQuery({ queryKey: SESSIONS, queryFn: () => unwrapData(client.GET('/auth/sessions', { params: { query: { limit: 50 } } })) });
  const revoke = useOp<string>((id) => ({ method: 'DELETE', path: '/auth/sessions/{session_id}', pathParams: { session_id: id } }), () => [SESSIONS]);
  const all = useOp<void>(() => ({ path: '/auth/sessions/revoke-all' }), () => [], () => void signOut());
  return (
    <section className="card stack-sm" aria-label={t.accountUi.sessions}>
      <h2>{t.accountUi.sessions}</h2>
      {q.isPending ? <Skeleton lines={2} /> : q.error ? <ErrorNote text={err(q.error)} /> : (
        <ul className="list">
          {q.data.map((s) => (
            <li key={s.session_id} className="item" style={{ flexWrap: 'wrap' }}>
              <span className="grow"><span className="title">{t.accountUi.method[s.auth_method] ?? s.auth_method}{s.device_label ? ` · ${s.device_label}` : ''}</span><br /><span className="small muted">{t.accountUi.lastSeen} {fmtDate(ts(s.last_seen_at), lang)}</span></span>
              {s.current ? <Pill tone="acid">{t.accountUi.current}</Pill> : <button className="btn small" disabled={revoke.isPending} onClick={() => revoke.mutate(s.session_id)}>{t.accountUi.revoke}</button>}
            </li>
          ))}
        </ul>
      )}
      {revoke.error ? <ErrorNote text={err(revoke.error)} /> : null}
      <ConfirmButton danger label={t.accountUi.signOutAll} pending={all.isPending} error={all.error} onRun={() => all.mutate()} />
    </section>
  );
}

function EmailChange({ pending }: { pending: Schemas['EmailChangeStatus'] | undefined }) {
  const { t } = useI18n();
  const err = useErrorText();
  const qc = useQueryClient();
  const refresh = (): void => void qc.invalidateQueries({ queryKey: keys.session });
  const [email, setEmail] = useState('');
  const [codeNew, setCodeNew] = useState('');
  const [codeOld, setCodeOld] = useState('');
  const [started, setStarted] = useState<Schemas['EmailChangeStatus'] | null>(null);
  const status = started ?? pending ?? null;
  const request = useOp<string, Schemas['EmailChangeStatus']>((e) => ({ path: '/users/me/email-change', body: { new_email: e } }), () => [], (r) => { setStarted(r); refresh(); });
  const confirm = useOp<void, Schemas['EmailChangeStatus']>(() => ({ path: '/users/me/email-change/confirm', body: { new_address_code: codeNew.replace(/\s/g, ''), ...(codeOld.trim() ? { old_address_code: codeOld.replace(/\s/g, '') } : {}) } }), () => [], () => { setStarted(null); refresh(); });
  const cancel = useOp<void>(() => ({ method: 'DELETE', path: '/users/me/email-change' }), () => [], () => { setStarted(null); refresh(); });
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    request.mutate(email.trim());
  };
  return (
    <section className="card stack-sm" aria-label={t.accountUi.emailChange}>
      <h2>{t.accountUi.emailChange}</h2>
      {status && status.status === 'CODES_SENT' ? (
        <form className="stack-sm" onSubmit={(e) => { e.preventDefault(); confirm.mutate(); }}>
          <p className="muted">{t.accountUi.pending} {status.new_email_hint ? `${t.accountUi.hint} ${status.new_email_hint}.` : ''}</p>
          <div className="field"><label htmlFor="cn">{t.accountUi.codeNew}</label><input id="cn" inputMode="numeric" value={codeNew} onChange={(e) => setCodeNew(e.target.value)} /></div>
          {status.old_address_code_required && <div className="field"><label htmlFor="co">{t.accountUi.codeOld}</label><input id="co" inputMode="numeric" value={codeOld} onChange={(e) => setCodeOld(e.target.value)} /></div>}
          {confirm.error ? <ErrorNote text={err(confirm.error)} /> : null}
          <div className="row"><button className="btn primary" type="submit" disabled={confirm.isPending || !codeNew.trim()}>{t.accountUi.confirm}</button>
            <button className="btn" type="button" disabled={cancel.isPending} onClick={() => cancel.mutate()}>{t.accountUi.cancel}</button></div>
        </form>
      ) : (
        <form className="stack-sm" onSubmit={submit}>
          <p className="small muted">{t.accountUi.emailChangeLead}</p>
          <div className="field"><label htmlFor="ne">{t.accountUi.newEmail}</label><input id="ne" type="email" value={email} onChange={(e) => setEmail(e.target.value)} /></div>
          {request.error ? <ErrorNote text={err(request.error)} /> : null}
          <button className="btn" type="submit" disabled={request.isPending || !email.trim()}>{t.accountUi.send}</button>
        </form>
      )}
    </section>
  );
}
