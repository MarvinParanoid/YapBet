import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { useAuth } from '../api/auth';
import { client, newKey, unwrapData, type Schemas } from '../api/client';
import { useCapabilities } from '../api/hooks';
import { useOp, withStepUp } from '../api/ops';
import { passkeyLogin, passkeyRegister, passkeysSupported } from '../api/passkey';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { ErrorNote, Pill, Seg, Skeleton } from '../ui/components';
import { ReasonForm } from '../ui/flows';
import { useErrorText } from '../ui/useErrorText';
import { StaffEconomy } from './StaffEconomy';

/**
 * Minimal staff console on frozen staff operations: report queue, held submissions, removals, community closure.
 * Staff sign in with a passkey and re-confirm with one (step-up) before each action; enrolment uses the operator's
 * one-time code. Identity reveal is intentionally not built here (operator CLI/API only, never a member view).
 */
export function Staff() {
  const { t } = useI18n();
  const { session, status, adopt } = useAuth();
  const err = useErrorText();
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const staff = session?.user.staff_role;
  const signIn = async (): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      adopt(await passkeyLogin());
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="stack">
      <h1>{t.staffUi.title}</h1>
      {status !== 'in' && (
        <div className="stack-sm">
          {error ? <ErrorNote text={err(error)} /> : null}
          <button className="btn primary" disabled={busy || !passkeysSupported()} onClick={() => void signIn()}>{busy ? t.staffUi.signingIn : t.staffUi.signIn}</button>
        </div>
      )}
      {status === 'in' && !staff && <div className="note warn" role="alert">{t.staffUi.notStaff}</div>}
      {status === 'in' && staff && (
        <>
          <Enrol />
          <Console />
        </>
      )}
    </div>
  );
}

function Enrol() {
  const { t } = useI18n();
  const err = useErrorText();
  const [code, setCode] = useState('');
  const [state, setState] = useState<'idle' | 'busy' | 'done'>('idle');
  const [error, setError] = useState<unknown>(null);
  const run = async (): Promise<void> => {
    setState('busy');
    setError(null);
    try {
      await passkeyRegister(code.trim(), 'staff passkey', newKey());
      setState('done');
    } catch (e) {
      setError(e);
      setState('idle');
    }
  };
  return (
    <details className="disclosure">
      <summary>{t.staffUi.enrol}</summary>
      <div className="stack-sm">
        <p className="small muted">{t.staffUi.enrolLead}</p>
        <div className="field"><label htmlFor="ec">{t.staffUi.enrolCode}</label><input id="ec" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="off" /></div>
        {error ? <ErrorNote text={err(error)} /> : null}
        {state === 'done' && <p role="status">OK</p>}
        <button className="btn" disabled={state === 'busy' || !code.trim()} onClick={() => void run()}>{t.staffUi.enrolCta}</button>
      </div>
    </details>
  );
}

type Tab = 'queue' | 'held' | 'content' | 'closure' | 'economy';
function Console() {
  const { t } = useI18n();
  const [tab, setTab] = useState<Tab>('queue');
  // the economy view exists only where the deployment issues currency itself (capabilities.economy.issuance_bounded)
  const economy = useCapabilities().data?.economy.issuance_bounded === true;
  return (
    <div className="stack">
      <p className="small muted">{t.staffUi.staffOnlyNote}</p>
      <Seg<Tab> label={t.staffUi.title} value={tab} onChange={setTab} options={[{ value: 'queue', label: t.staffUi.queue }, { value: 'held', label: t.staffUi.held }, { value: 'content', label: t.staffUi.content }, { value: 'closure', label: t.staffUi.closure }, ...(economy ? [{ value: 'economy' as const, label: t.economyUi.tab }] : [])]} />
      {tab === 'queue' && <Queue />}
      {tab === 'held' && <Held />}
      {tab === 'content' && <Content />}
      {tab === 'closure' && <Closure />}
      {tab === 'economy' && economy && <StaffEconomy />}
    </div>
  );
}

const QKEY = ['staff', 'reports'] as const;

function Queue() {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const [status, setStatus] = useState<'OPEN' | 'IN_REVIEW' | 'ALL'>('OPEN');
  const q = useQuery({ queryKey: [...QKEY, status], queryFn: () => withStepUp(() => unwrapData(client.GET('/staff/reports', { params: { query: { status, limit: 50 } } }))) });
  const [sel, setSel] = useState<string | null>(null);
  return (
    <div className="stack-sm">
      <Seg<'OPEN' | 'IN_REVIEW' | 'ALL'> label={t.staffUi.queue} value={status} onChange={setStatus} options={[{ value: 'OPEN', label: t.staffUi.open }, { value: 'IN_REVIEW', label: t.staffUi.review }, { value: 'ALL', label: t.staffUi.all }]} />
      {q.isPending ? <Skeleton /> : q.error ? <ErrorNote text={err(q.error)} onRetry={() => void q.refetch()} /> : q.data.length === 0 ? <p className="muted">{t.staffUi.noReports}</p> : (
        <ul className="list">{q.data.map((r) => (
          <li key={r.report_id} className="card stack-sm" data-testid="staff-report">
            <div className="row between"><span className="title">{t.flows.categories[r.category] ?? r.category}</span><Pill>{r.status}</Pill></div>
            <p className="small muted">{t.staffUi.target}: {r.target.type} <span className="num">{r.target.id}</span> · {fmtDate(ts(r.created_at), lang)}</p>
            {r.text && <p className="pre">{r.text}</p>}
            <button className="btn small" aria-expanded={sel === r.report_id} onClick={() => setSel(sel === r.report_id ? null : r.report_id)}>{t.staffUi.review}</button>
            {sel === r.report_id && <ReportDetail id={r.report_id} />}
          </li>))}</ul>
      )}
    </div>
  );
}

function ReportDetail({ id }: { id: string }) {
  const { t } = useI18n();
  const q = useQuery({ queryKey: [...QKEY, 'one', id], queryFn: () => withStepUp(() => unwrapData(client.GET('/staff/reports/{report_id}', { params: { path: { report_id: id } } }))) });
  const [action, setAction] = useState<Schemas['StaffReportDecisionRequest']['action']>('START_REVIEW');
  const decide = useOp<{ reason: string }>((v) => ({ path: '/staff/reports/{report_id}/decision', pathParams: { report_id: id }, body: { action, reason: v.reason } }), () => [QKEY], undefined, { stepUp: true });
  return (
    <div className="stack-sm">
      {q.data?.target_snapshot && <details><summary>{t.staffUi.snapshot}</summary><pre className="pre small">{JSON.stringify(q.data.target_snapshot, null, 2)}</pre></details>}
      <ReasonForm label={t.staffUi.reason} cta={action === 'DISMISS' ? t.staffUi.dismiss : action === 'MARK_ACTIONED' ? t.staffUi.actioned : t.staffUi.startReview} pending={decide.isPending} error={decide.error} onSubmit={(reason) => decide.mutate({ reason })}>
        <Seg<typeof action> label={t.staffUi.review} value={action} onChange={setAction} options={[{ value: 'START_REVIEW', label: t.staffUi.startReview }, { value: 'DISMISS', label: t.staffUi.dismiss }, { value: 'MARK_ACTIONED', label: t.staffUi.actioned }]} />
      </ReasonForm>
    </div>
  );
}

function Held() {
  const { t } = useI18n();
  const err = useErrorText();
  const q = useQuery({ queryKey: ['staff', 'held'], queryFn: () => withStepUp(() => unwrapData(client.GET('/staff/review-requests', { params: { query: { limit: 50 } } }))) });
  if (q.isPending) return <Skeleton />;
  if (q.error) return <ErrorNote text={err(q.error)} />;
  if (q.data.length === 0) return <p className="muted">{t.staffUi.noHeld}</p>;
  return <ul className="list">{q.data.map((r) => <HeldRow key={r.review_request.review_request_id} r={r} />)}</ul>;
}

function HeldRow({ r }: { r: Schemas['StaffReviewRequest'] }) {
  const { t } = useI18n();
  const id = r.review_request.review_request_id;
  const [decision, setDecision] = useState<'APPROVE' | 'REJECT'>('APPROVE');
  const op = useOp<{ note: string }>((v) => ({ path: '/staff/review-requests/{review_request_id}/decision', pathParams: { review_request_id: id }, body: { decision, staff_note: v.note, ...(decision === 'REJECT' ? { author_message: v.note } : {}) } }), () => [['staff', 'held']], undefined, { stepUp: true });
  return (
    <li className="card stack-sm">
      <div className="title">{r.review_request.title ?? r.review_request.kind}</div>
      <p className="small muted">{r.matched_categories.join(', ')}</p>
      <ReasonForm label={t.staffUi.reason} cta={decision === 'APPROVE' ? t.staffUi.approve : t.staffUi.reject} pending={op.isPending} error={op.error} onSubmit={(note) => op.mutate({ note })}>
        <Seg<typeof decision> label={t.staffUi.held} value={decision} onChange={setDecision} options={[{ value: 'APPROVE', label: t.staffUi.approve }, { value: 'REJECT', label: t.staffUi.reject }]} />
      </ReasonForm>
    </li>
  );
}

function Content() {
  const { t } = useI18n();
  const [kind, setKind] = useState<'markets' | 'challenges' | 'comments'>('markets');
  const [id, setId] = useState('');
  const [done, setDone] = useState(false);
  const paths = { markets: ['/staff/markets/{market_id}/removal', 'market_id'], challenges: ['/staff/challenges/{challenge_id}/removal', 'challenge_id'], comments: ['/staff/comments/{comment_id}/removal', 'comment_id'] } as const;
  const op = useOp<{ reason: string }>((v) => ({ path: paths[kind][0], pathParams: { [paths[kind][1]]: id.trim() }, body: { reason: v.reason } }), () => [QKEY], () => setDone(true), { stepUp: true });
  return (
    <div className="stack-sm">
      <Seg<typeof kind> label={t.staffUi.content} value={kind} onChange={(k) => { setKind(k); setDone(false); }} options={[{ value: 'markets', label: t.staffUi.removeMarket }, { value: 'challenges', label: t.staffUi.removeChallenge }, { value: 'comments', label: t.staffUi.removeComment }]} />
      <div className="field"><label htmlFor="sid">{t.staffUi.itemId}</label><input id="sid" value={id} onChange={(e) => setId(e.target.value)} autoComplete="off" /></div>
      {done && <p role="status">{t.staffUi.removed}</p>}
      <ReasonForm danger label={t.staffUi.reason} cta={t.staffUi.removeCta} pending={op.isPending} error={op.error} onSubmit={(reason) => { setDone(false); if (id.trim()) op.mutate({ reason }); }} />
    </div>
  );
}

function Closure() {
  const { t } = useI18n();
  const err = useErrorText();
  const [id, setId] = useState('');
  const [asked, setAsked] = useState('');
  const q = useQuery({ queryKey: ['staff', 'closure', asked], enabled: asked !== '', retry: false, queryFn: () => withStepUp(() => unwrapData(client.GET('/staff/communities/{community_id}/closure', { params: { path: { community_id: asked } } }))), refetchInterval: 10_000 });
  const close = useOp<{ reason: string }>((v) => ({ path: '/staff/communities/{community_id}/closure', pathParams: { community_id: id.trim() }, body: { reason: v.reason } }), () => [['staff', 'closure']], () => setAsked(id.trim()), { stepUp: true });
  const p = q.data?.progress;
  return (
    <div className="stack-sm">
      <div className="field"><label htmlFor="cid">{t.staffUi.communityId}</label><input id="cid" value={id} onChange={(e) => setId(e.target.value)} autoComplete="off" /></div>
      <button className="btn small" style={{ alignSelf: 'flex-start' }} disabled={!id.trim()} onClick={() => setAsked(id.trim())}>{t.staffUi.loadClosure}</button>
      {q.error ? <ErrorNote text={err(q.error)} /> : null}
      {p && <dl className="facts card" data-testid="closure">{Object.entries(p).map(([k, v]) => <><dt key={`${k}-t`}>{t.staffUi.progress[k] ?? k}</dt><dd key={`${k}-v`}>{String(v)}</dd></>)}</dl>}
      <ReasonForm danger label={t.staffUi.reason} cta={t.staffUi.closeCta} pending={close.isPending} error={close.error} onSubmit={(reason) => id.trim() && close.mutate({ reason })} />
    </div>
  );
}
