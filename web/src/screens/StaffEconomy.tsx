import { useQuery } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { client, unwrapData, type Schemas } from '../api/client';
import { useOp, withStepUp } from '../api/ops';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { parseYap } from '../lib/money';
import { ErrorNote, Pill, Skeleton, Yap } from '../ui/components';
import { useErrorText } from '../ui/useErrorText';

const KEY = ['staff', 'economy'] as const;
type Freeze = Schemas['WalletFreezeState'];

/**
 * Staff economy view and issuance (Standalone only; standalone-contract §8): the cap, the issued total, the grant budget,
 * the pauses and the last ledger check, and the OPERATOR's issuance of internal currency into the grant budget (step-up,
 * audited). Both calls re-confirm with a passkey; a deployment that does not provide them answers NOT_AVAILABLE_IN_MODE.
 */
export function StaffEconomy() {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const e = t.economyUi;
  const q = useQuery({ queryKey: KEY, retry: false, queryFn: () => withStepUp(() => unwrapData(client.GET('/staff/wallet/economy'))) });
  if (q.isPending) return <Skeleton />;
  if (q.error) return <ErrorNote text={err(q.error)} onRetry={() => void q.refetch()} />;
  const d = q.data;
  const freeze = (label: string, f: Freeze) => (
    <>
      <dt>{label}</dt>
      <dd><Pill tone={f.frozen ? 'warn' : ''}>{f.frozen ? e.paused : e.running}</Pill></dd>
    </>
  );
  return (
    <div className="stack-sm" data-testid="staff-economy">
      <p className="small muted">{e.lead}</p>
      <dl className="facts card">
        <dt>{e.cap}</dt><dd data-testid="eco-cap"><Yap v={d.issuance.cap} coin={false} /></dd>
        <dt>{e.issued}</dt><dd data-testid="eco-issued"><Yap v={d.issuance.issued_total} coin={false} /></dd>
        <dt>{e.remaining}</dt><dd data-testid="eco-remaining"><Yap v={d.issuance.remaining_cap} coin={false} /></dd>
        <dt>{e.lastIssued}</dt><dd>{d.issuance.last_issued_at ? fmtDate(ts(d.issuance.last_issued_at), lang) : e.never}</dd>
        <dt>{e.budget}</dt><dd data-testid="eco-budget"><Yap v={d.grant_budget.balance} coin={false} /></dd>
        <dt>{e.liabilities}</dt><dd><Yap v={d.liabilities_total} coin={false} /></dd>
        {freeze(e.settlement, d.settlement_freeze)}
        {freeze(e.exposure, d.exposure_freeze)}
        {freeze(e.withdrawals, d.withdrawals_freeze)}
        <dt>{e.invariant}</dt><dd>{d.last_invariant_run ? `${d.last_invariant_run.status === 'PASS' ? e.pass : e.fail} · ${fmtDate(ts(d.last_invariant_run.finished_at), lang)}` : e.notRun}</dd>
        <dt>{e.asOf}</dt><dd>{fmtDate(ts(d.as_of), lang)}</dd>
      </dl>
      <IssueForm />
    </div>
  );
}

function IssueForm() {
  const { t, yap } = useI18n();
  const e = t.economyUi;
  const [amount, setAmount] = useState('');
  const [reason, setReason] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const yip = parseYap(amount);
  const op = useOp<{ amount: string; confirm_amount: string; reason: string }, Schemas['StaffIssuanceResult']>(
    (v) => ({ path: '/staff/wallet/grant-budget/issuance', body: v }),
    () => [KEY],
    (r) => {
      setDone(e.done(yap(r.issued), yap(r.remaining_cap)));
      setAmount('');
      setReason('');
      setConfirming(false);
    },
    { stepUp: true },
  );
  const err = useErrorText();
  const submit = (ev: FormEvent): void => {
    ev.preventDefault();
    setDone(null);
    if (yip && yip !== '0' && reason.trim().length >= 20) setConfirming(true); // review first; the request is sent on confirmation
  };
  const confirm = (): void => {
    if (yip && yip !== '0') op.mutate({ amount: yip, confirm_amount: yip, reason: reason.trim() });
  };
  return (
    <form className="card stack-sm" onSubmit={submit} noValidate aria-label={e.issueTitle}>
      <h2>{e.issueTitle}</h2>
      <p className="small muted">{e.issueLead}</p>
      <div className="field">
        <label htmlFor="iamt">{e.amount}</label>
        <input id="iamt" inputMode="decimal" autoComplete="off" value={amount} onChange={(x) => setAmount(x.target.value)} aria-invalid={amount !== '' && (!yip || yip === '0')} />
        {amount !== '' && (!yip || yip === '0') && <span className="error">{e.badAmount}</span>}
      </div>
      <div className="field">
        <label htmlFor="irs">{e.reason}</label>
        <textarea id="irs" maxLength={2000} value={reason} onChange={(x) => setReason(x.target.value)} />
      </div>
      {confirming && yip && (
        <div className="card stack-sm" role="group" aria-label={e.confirmTitle} data-testid="issue-confirm">
          <h3>{e.confirmTitle}</h3>
          <p>{e.confirmBody(yap(yip))}</p>
          <div className="row">
            <button className="btn primary" type="button" onClick={confirm} disabled={op.isPending}>{op.isPending ? '…' : e.confirmCta}</button>
            <button className="btn" type="button" onClick={() => setConfirming(false)} disabled={op.isPending}>{e.confirmCancel}</button>
          </div>
        </div>
      )}
      {op.error ? <ErrorNote text={err(op.error)} /> : null}
      {done && <p role="status" data-testid="issue-done">{done}</p>}
      <button className="btn primary" type="submit" style={{ alignSelf: 'flex-start' }} disabled={op.isPending || confirming || !yip || yip === '0' || reason.trim().length < 20}>{e.issueCta}</button>
    </form>
  );
}
