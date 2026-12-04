import { useState } from 'react';
import { ApiError } from '../api/client';
import { useAcceptChallenge, useChallenge, useChallengeQuote, useChallengeSimple } from '../api/hooks';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { parseYap } from '../lib/money';
import { ErrorNote, Pill, Skeleton, Stamp, Who, Yap } from '../ui/components';
import { Link } from '../ui/router';
import { useErrorText } from '../ui/useErrorText';
import { NotFound } from './System';
import { SideLabel } from './parts';
import { ChallengeFlows } from './ChallengeFlows';
import { ReportButton } from '../ui/flows';

export function ChallengeScreen({ cid, chid }: { cid: string; chid: string }) {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const q = useChallenge(chid);
  if (q.isPending) return <Skeleton lines={5} />;
  if (q.error) return (q.error as ApiError).status === 404 ? <NotFound /> : <ErrorNote text={err(q.error)} onRetry={() => void q.refetch()} />;
  const c = q.data;
  const s = c.settlement_summary;
  return (
    <div className="stack">
      <Link to={`/c/${cid}/challenges`} className="small">← {t.community.challenges}</Link>
      <header className="stack-sm">
        <Pill tone={c.status === 'OPEN' ? 'acid' : c.status === 'DISPUTED' ? 'warn' : ''}>{t.challenge.status[c.status] ?? c.status}</Pill>
        <h1 style={{ overflowWrap: 'anywhere' }}>{c.claim}</h1>
        <p className="row" style={{ gap: 6 }}><Who m={c.proposer} /> {t.challenge.theySay('')}<b><SideLabel side={c.proposer_side} /></b> → <Who m={c.opponent} /></p>
      </header>
      <section className="card stack-sm">
        <dl className="facts">
          <dt>{t.market.criteria}</dt><dd className="pre">{c.yes_criteria}</dd>
          <dt>{t.market.source}</dt><dd className="pre">{c.source}</dd>
          <dt>{t.challenge.theirStake}</dt><dd><Yap v={c.proposer_stake} /></dd>
          <dt>{t.challenge.askedStake}</dt><dd><Yap v={c.asked_stake} /></dd>
          {c.matched_stake && <><dt>{t.challenge.matched}</dt><dd><Yap v={c.matched_stake} /></dd></>}
          <dt>{t.challenge.acceptBy}</dt><dd>{fmtDate(ts(c.accept_deadline), lang)}</dd>
          <dt>{t.challenge.closeAt}</dt><dd>{fmtDate(ts(c.close_at), lang)}</dd>
          {c.arbiter && <><dt>{t.challenge.arbiter}</dt><dd><Who m={c.arbiter} /></dd></>}
        </dl>
      </section>
      {s && <section className="card row between"><span className="kicker">{t.market.settled}</span><Stamp kind={s.outcome === 'YES' ? 'yes' : s.outcome === 'NO' ? 'no' : 'void'}>{t.market.outcome[s.outcome] ?? s.outcome}</Stamp></section>}
      {c.proposal && (
        <section className="card stack-sm"><h2>{t.challenge.proposal}</h2><Stamp kind={c.proposal.outcome === 'YES' ? 'yes' : c.proposal.outcome === 'NO' ? 'no' : 'void'}>{t.market.outcome[c.proposal.outcome]}</Stamp>{c.proposal.note && <p className="pre">{c.proposal.note}</p>}</section>
      )}
      {c.actions.includes('ACCEPT') && <AcceptPanel id={chid} asked={c.asked_stake} termsVersion={c.terms_version} />}
      {c.actions.includes('DECLINE') && <Simple id={chid} op="decline" label={t.challenge.decline} />}
      {c.actions.includes('WITHDRAW') && <Simple id={chid} op="withdraw" label={t.challenge.withdraw} />}
      <ChallengeFlows c={c} cid={cid} />
      {c.actions.includes('REPORT') && <div><ReportButton cid={cid} type="CHALLENGE" id={chid} /></div>}
    </div>
  );
}

function Simple({ id, op, label }: { id: string; op: 'decline' | 'withdraw'; label: string }) {
  const err = useErrorText();
  const m = useChallengeSimple(id, op);
  return (
    <div className="stack-sm">
      {m.error && <ErrorNote text={err(m.error)} />}
      <button className="btn danger" disabled={m.isPending} onClick={() => m.mutate()}>{label}</button>
    </div>
  );
}

function AcceptPanel({ id, asked, termsVersion }: { id: string; asked: string; termsVersion: number }) {
  const { t } = useI18n();
  const err = useErrorText();
  const [amountText, setAmount] = useState('');
  const amount = parseYap(amountText);
  const quote = useChallengeQuote(id, amount && amount !== '0' ? amount : null);
  const accept = useAcceptChallenge(id);
  const q = quote.data;
  const termsChanged = accept.error instanceof ApiError && accept.error.code === 'TERMS_CHANGED';
  return (
    <section className="card stack" aria-label={t.challenge.accept}>
      <h2>{t.challenge.accept}</h2>
      <div className="field">
        <label htmlFor="amt">{t.challenge.acceptAmount}</label>
        <input id="amt" inputMode="decimal" value={amountText} onChange={(e) => setAmount(e.target.value)} placeholder={asked} aria-invalid={amountText !== '' && !amount} />
      </div>
      {q && (
        <div className="stack-sm" aria-live="polite">
          <div className="row between"><span className="muted">{t.challenge.youMayLose}</span><Yap v={q.opponent_max_loss} /></div>
          <div className="row between"><span className="muted">{t.challenge.youMayGain}</span><Yap v={q.opponent_net_gain} /></div>
        </div>
      )}
      {termsChanged && <div className="note warn">{t.challenge.termsChanged}</div>}
      {accept.error && <ErrorNote text={err(accept.error)} />}
      <button className="btn primary" disabled={accept.isPending || !amount || !q} onClick={() => q && accept.mutate({ amount: q.amount, terms: q.terms ?? { terms_version: termsVersion, matched_stake: q.matched_stake }, probability: null })}>
        {accept.isPending ? t.common.saving : t.challenge.accept}
      </button>
    </section>
  );
}
