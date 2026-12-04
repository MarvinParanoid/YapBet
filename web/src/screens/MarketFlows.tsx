import { useQuery } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { client, unwrapData, type Schemas } from '../api/client';
import { keys } from '../api/hooks';
import { useOp } from '../api/ops';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { evidenceFrom } from '../lib/evidence';
import { ErrorNote, Pill, Seg, Skeleton, Stamp, Who } from '../ui/components';
import { ConfirmButton, ReasonForm } from '../ui/flows';
import { useErrorText } from '../ui/useErrorText';

type Market = Schemas['Market'];
type Outcome = 'YES' | 'NO' | 'INVALID';
const GROUNDS: Schemas['DisputeGround'][] = ['WRONG_OUTCOME', 'EVIDENCE_INSUFFICIENT', 'WRONG_EVENT_TIME', 'SHOULD_BE_INVALID', 'OTHER'];

const disputeKey = (mid: string): readonly unknown[] => ['dispute', mid];
const marketInv = (mid: string) => [keys.market(mid), disputeKey(mid), keys.balance, keys.history];

export function useDispute(mid: string, enabled: boolean) {
  return useQuery({ queryKey: disputeKey(mid), enabled, queryFn: () => unwrapData(client.GET('/markets/{market_id}/dispute', { params: { path: { market_id: mid } } })), refetchInterval: 30_000 });
}

/** Dispute, join, review claim, decision and vote (H13/D107), driven by `market.actions`. */
export function DisputeSection({ m }: { m: Market }) {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const mid = m.market_id;
  const showDispute = m.status === 'DISPUTED' || !!m.dispute_status;
  const d = useDispute(mid, showDispute);
  const a = m.actions;
  const open = useOp<{ ground: Schemas['DisputeGround']; reason: string; evidence: string }>(
    (v) => ({ path: '/markets/{market_id}/disputes', pathParams: { market_id: mid }, body: { ground: v.ground, reason: v.reason, evidence: evidenceFrom(v.evidence) } }), () => marketInv(mid));
  const claim = useOp<void>(() => ({ path: '/markets/{market_id}/dispute/claim', pathParams: { market_id: mid } }), () => marketInv(mid));
  const vote = useOp<Outcome>((v) => ({ path: '/markets/{market_id}/dispute/votes', pathParams: { market_id: mid }, body: { vote: v } }), () => marketInv(mid));
  const decide = useOp<{ decision: Schemas['DisputeDecision']; outcome?: Outcome; reason: string }>(
    (v) => ({ path: '/markets/{market_id}/dispute/decision', pathParams: { market_id: mid }, body: { decision: v.decision, reason: v.reason, ...(v.outcome ? { outcome: v.outcome } : {}) } }), () => marketInv(mid));
  const [ground, setGround] = useState<Schemas['DisputeGround']>('WRONG_OUTCOME');
  const [ev, setEv] = useState('');
  const [decision, setDecision] = useState<Schemas['DisputeDecision']>('CONFIRM');
  const [outcome, setOutcome] = useState<Outcome>('YES');
  const canOpen = a.includes('DISPUTE') || a.includes('JOIN_DISPUTE');
  if (!showDispute && !canOpen) return null;
  const x = d.data;
  return (
    <section className="card stack" aria-label={t.flows.dispute}>
      <h2>{t.flows.dispute}</h2>
      {showDispute && d.isPending && <Skeleton lines={2} />}
      {x && (
        <div className="stack-sm" data-testid="dispute">
          <div className="row"><Pill tone="warn">{t.flows.disputeStatus[x.status] ?? x.status}</Pill>
            <span className="small muted">{t.flows.decider[x.decider.step]}{x.decider.reviewer ? <> <Who m={x.decider.reviewer} /></> : null}</span></div>
          {x.vote_ends_at && <p className="small muted">{t.flows.voteEnds} {fmtDate(ts(x.vote_ends_at), lang)}</p>}
          {x.claims.map((c, i) => (
            <article key={i} className="comment"><div className="small muted">{t.flows.claimant}: {'member' in c.claimant ? <Who m={c.claimant.member} /> : <span>{c.claimant.pseudonym}</span>} · {t.flows.grounds[c.ground]}</div><p className="pre">{c.reason}</p></article>
          ))}
          {'vote_tally' in x && x.vote_tally && <p className="small">{t.market.yesSide} {x.vote_tally.YES} · {t.market.noSide} {x.vote_tally.NO} · {t.market.outcome['INVALID']} {x.vote_tally.INVALID}</p>}
          {'votes' in x && x.votes && x.votes.length > 0 && <p className="small">{x.votes.map((v) => `${v.voter.display_name}: ${t.market.outcome[v.vote]}`).join(' · ')}</p>}
          {x.my_vote && <p className="small">{t.flows.myVote}: <b>{t.market.outcome[x.my_vote]}</b></p>}
          {x.decision && <div className="row"><span className="kicker">{t.flows.decided}</span><Stamp kind={x.decision.outcome === 'YES' ? 'yes' : x.decision.outcome === 'NO' ? 'no' : 'void'}>{t.market.outcome[x.decision.outcome] ?? x.decision.outcome}</Stamp></div>}
        </div>
      )}
      {a.includes('VOTE') && (
        <div className="stack-sm"><span className="label">{t.flows.castVote}</span>
          <Seg<Outcome> label={t.flows.castVote} value={(x?.my_vote as Outcome | undefined) ?? ('' as Outcome)} onChange={(v) => vote.mutate(v)} options={(['YES', 'NO', 'INVALID'] as const).map((o) => ({ value: o, label: t.market.outcome[o] ?? o }))} />
          {vote.error ? <ErrorNote text={err(vote.error)} /> : null}
        </div>
      )}
      {a.includes('CLAIM_REVIEW') && <ConfirmButton label={t.flows.claimReview} primary pending={claim.isPending} error={claim.error} onRun={() => claim.mutate()} />}
      {a.includes('DECIDE') && (
        <ReasonForm title={t.flows.decide} label={t.flows.reason} cta={t.flows.decide} pending={decide.isPending} error={decide.error} onSubmit={(reason) => decide.mutate({ decision, reason, ...(decision === 'CHANGE' ? { outcome } : {}) })}>
          <Seg<Schemas['DisputeDecision']> label={t.flows.decide} value={decision} onChange={setDecision} options={(['CONFIRM', 'CHANGE', 'INVALID'] as const).map((o) => ({ value: o, label: t.flows.decisions[o] ?? o }))} />
          {decision === 'CHANGE' && <Seg<Outcome> label={t.flows.newOutcome} value={outcome} onChange={setOutcome} options={(['YES', 'NO'] as const).map((o) => ({ value: o, label: t.market.outcome[o] ?? o }))} />}
        </ReasonForm>
      )}
      {canOpen && (
        <ReasonForm title={a.includes('JOIN_DISPUTE') ? t.flows.joinDispute : t.flows.openDispute} label={t.flows.reason} cta={a.includes('JOIN_DISPUTE') ? t.flows.joinDispute : t.flows.openDispute} pending={open.isPending} error={open.error} onSubmit={(reason) => open.mutate({ ground, reason, evidence: ev })}>
          <div className="field"><label htmlFor="gr">{t.flows.ground}</label>
            <select id="gr" value={ground} onChange={(e) => setGround(e.target.value as typeof ground)}>{GROUNDS.map((g) => <option key={g} value={g}>{t.flows.grounds[g]}</option>)}</select></div>
          <div className="field"><label htmlFor="ge">{t.market.resolveEvidence} ({t.common.optional})</label><input id="ge" value={ev} onChange={(e) => setEv(e.target.value)} /></div>
        </ReasonForm>
      )}
    </section>
  );
}

/** Subject markets (D86 foundation): the named member consents to, or declines, the stored draft. */
export function ConsentPanel({ m }: { m: Market }) {
  const { t } = useI18n();
  const mid = m.market_id;
  const consent = useOp<string>((hash) => ({ path: '/markets/{market_id}/consent', pathParams: { market_id: mid }, body: { draft_hash: hash } }), () => [keys.market(mid)]);
  const decline = useOp<void>(() => ({ path: '/markets/{market_id}/consent-decline', pathParams: { market_id: mid } }), () => [keys.market(mid)]);
  if (!m.actions.includes('CONSENT') && !m.actions.includes('DECLINE')) return null;
  return (
    <section className="card stack-sm" aria-label={t.flows.consentTitle}>
      <h2>{t.flows.consentTitle}</h2>
      <p>{t.flows.consentLead}</p>
      <div className="row">
        {m.actions.includes('CONSENT') && m.consent_draft && <ConfirmButton primary label={t.flows.consent} pending={consent.isPending} error={consent.error} onRun={() => consent.mutate(m.consent_draft?.draft_hash ?? '')} />}
        {m.actions.includes('DECLINE') && <ConfirmButton danger label={t.flows.declineConsent} pending={decline.isPending} error={decline.error} onRun={() => decline.mutate()} />}
      </div>
    </section>
  );
}

/** Creator/admin tools: cancel with a reason, withdraw, clarify. */
export function CreatorTools({ m }: { m: Market }) {
  const { t } = useI18n();
  const mid = m.market_id;
  const cancel = useOp<string>((reason) => ({ path: '/markets/{market_id}/cancellation', pathParams: { market_id: mid }, body: { reason } }), () => marketInv(mid));
  const withdraw = useOp<void>(() => ({ path: '/markets/{market_id}/withdrawal', pathParams: { market_id: mid } }), () => marketInv(mid));
  const clarify = useOp<string>((text) => ({ path: '/markets/{market_id}/clarifications', pathParams: { market_id: mid }, body: { text } }), () => [keys.market(mid)]);
  const err = useErrorText();
  const [text, setText] = useState('');
  const a = m.actions;
  if (!a.includes('CANCEL') && !a.includes('WITHDRAW') && !a.includes('CLARIFY')) return null;
  const submitClarify = (e: FormEvent): void => {
    e.preventDefault();
    if (text.trim()) clarify.mutate(text.trim(), { onSuccess: () => setText('') });
  };
  return (
    <section className="card stack" aria-label={t.flows.tools}>
      <h2>{t.flows.tools}</h2>
      {a.includes('CLARIFY') && (
        <form className="stack-sm" onSubmit={submitClarify}>
          <div className="field"><label htmlFor="cl">{t.flows.clarify}</label><textarea id="cl" maxLength={500} value={text} onChange={(e) => setText(e.target.value)} /></div>
          {clarify.error ? <ErrorNote text={err(clarify.error)} /> : null}
          <button className="btn small" type="submit" style={{ alignSelf: 'flex-start' }} disabled={clarify.isPending || !text.trim()}>{t.flows.clarifyCta}</button>
        </form>
      )}
      {a.includes('WITHDRAW') && <ConfirmButton danger label={t.flows.withdraw} pending={withdraw.isPending} error={withdraw.error} onRun={() => withdraw.mutate()} />}
      {a.includes('CANCEL') && <ReasonForm danger label={t.flows.cancelReason} cta={t.flows.cancel} pending={cancel.isPending} error={cancel.error} onSubmit={(r) => cancel.mutate(r)} />}
    </section>
  );
}
