import { useState } from 'react';
import { keys, useMembers } from '../api/hooks';
import type { Schemas } from '../api/client';
import { useOp } from '../api/ops';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { evidenceFrom } from '../lib/evidence';
import { Pill, Seg, Who } from '../ui/components';
import { ConfirmButton, ReasonForm } from '../ui/flows';

type Challenge = Schemas['Challenge'];
type Outcome = 'YES' | 'NO' | 'INVALID';
const inv = (id: string) => [keys.challenge(id), keys.balance, keys.history];

/** Outcome proposal, confirmation, disagreement, joint decider nomination (H13), arbiter and decider steps (H14). */
export function ChallengeFlows({ c, cid }: { c: Challenge; cid: string }) {
  const { t, lang } = useI18n();
  const id = c.challenge_id;
  const a = c.actions;
  const propose = useOp<{ outcome: Outcome; note: string }>((v) => ({ path: '/challenges/{challenge_id}/outcome-proposal', pathParams: { challenge_id: id }, body: { outcome: v.outcome, evidence: evidenceFrom(v.note), ...(v.note.trim() && !/^https?:\/\//.test(v.note.trim()) ? { note: v.note.trim() } : {}) } }), () => inv(id));
  const confirm = useOp<void>(() => ({ path: '/challenges/{challenge_id}/confirmation', pathParams: { challenge_id: id } }), () => inv(id));
  const disagree = useOp<string>((reason) => ({ path: '/challenges/{challenge_id}/disagreement', pathParams: { challenge_id: id }, body: { reason } }), () => inv(id));
  const nominate = useOp<string>((nominee) => ({ path: '/challenges/{challenge_id}/decider-nomination', pathParams: { challenge_id: id }, body: { nominee_member_id: nominee } }), () => inv(id));
  const decide = useOp<{ decision: Schemas['DisputeDecision']; outcome?: Outcome; reason: string }>((v) => ({ path: '/challenges/{challenge_id}/decision', pathParams: { challenge_id: id }, body: { decision: v.decision, reason: v.reason, ...(v.outcome ? { outcome: v.outcome } : {}) } }), () => inv(id));
  const refuse = useOp<void>(() => ({ path: '/challenges/{challenge_id}/arbitration-refusal', pathParams: { challenge_id: id } }), () => inv(id));
  const cancelConsent = useOp<void>(() => ({ path: '/challenges/{challenge_id}/cancel-consent', pathParams: { challenge_id: id } }), () => inv(id));
  const members = useMembers(cid);
  const [outcome, setOutcome] = useState<Outcome>('YES');
  const [nominee, setNominee] = useState('');
  const [decision, setDecision] = useState<Schemas['DisputeDecision']>('CONFIRM');
  const [newOutcome, setNewOutcome] = useState<Outcome>('YES');
  const d = c.dispute;
  const eligible = (members.data ?? []).filter((m) => m.member.status === 'ACTIVE' && m.member.member_id !== c.proposer.member_id && m.member.member_id !== c.opponent.member_id);
  return (
    <>
      {d && (
        <section className="card stack-sm" data-testid="challenge-dispute" aria-label={t.flows.dispute}>
          <h2>{t.flows.dispute}</h2>
          <div className="row"><Pill tone="warn">{t.flows.deciderSource[d.decider_source]}</Pill>{d.decider && <Who m={d.decider} />}</div>
          <p className="pre">{d.reason}</p>
          {d.agreement_deadline && <p className="small muted">{t.flows.agreeBy} {fmtDate(ts(d.agreement_deadline), lang)}</p>}
          {d.decider_deadline && <p className="small muted">{t.flows.decideBy} {fmtDate(ts(d.decider_deadline), lang)}</p>}
          {d.arbiter_declined && <p className="small muted">{t.flows.arbiterDeclined}</p>}
          {d.other_party_nominated && <p className="small muted">{t.flows.otherNominated}</p>}
          {d.decision && <p>{t.flows.decided}: <b>{t.market.outcome[d.decision.outcome] ?? d.decision.outcome}</b></p>}
        </section>
      )}
      {a.includes('PROPOSE_OUTCOME') && (
        <ReasonForm title={t.challenge.proposeOutcome} label={t.market.resolveEvidence} cta={t.challenge.proposeOutcome} pending={propose.isPending} error={propose.error} onSubmit={(note) => propose.mutate({ outcome, note })}>
          <Seg<Outcome> label={t.challenge.proposal} value={outcome} onChange={setOutcome} options={(['YES', 'NO', 'INVALID'] as const).map((o) => ({ value: o, label: t.market.outcome[o] ?? o }))} />
        </ReasonForm>
      )}
      {a.includes('CONFIRM') && <ConfirmButton primary label={t.challenge.confirm} pending={confirm.isPending} error={confirm.error} onRun={() => confirm.mutate()} />}
      {a.includes('DISAGREE') && <ReasonForm danger title={t.challenge.disagree} label={t.flows.reason} cta={t.challenge.disagree} pending={disagree.isPending} error={disagree.error} onSubmit={(r) => disagree.mutate(r)} />}
      {a.includes('NOMINATE_DECIDER') && (
        <section className="card stack-sm" aria-label={t.flows.nominate}>
          <h2>{t.flows.nominate}</h2>
          <p className="small muted">{t.flows.nominateLead}</p>
          <div className="field"><label htmlFor="nm">{t.flows.nominee}</label>
            <select id="nm" value={nominee} onChange={(e) => setNominee(e.target.value)}><option value="">{t.create.pick}</option>{eligible.map((m) => <option key={m.member.member_id} value={m.member.member_id}>{m.member.display_name}</option>)}</select></div>
          <ConfirmButton primary label={t.flows.nominate} pending={nominate.isPending} error={nominate.error} onRun={() => nominee && nominate.mutate(nominee)} />
        </section>
      )}
      {a.includes('DECIDE') && (
        <ReasonForm title={t.flows.decide} label={t.flows.reason} cta={t.flows.decide} pending={decide.isPending} error={decide.error} onSubmit={(reason) => decide.mutate({ decision, reason, ...(decision === 'CHANGE' ? { outcome: newOutcome } : {}) })}>
          <Seg<Schemas['DisputeDecision']> label={t.flows.decide} value={decision} onChange={setDecision} options={(['CONFIRM', 'CHANGE', 'INVALID'] as const).map((o) => ({ value: o, label: t.flows.decisions[o] ?? o }))} />
          {decision === 'CHANGE' && <Seg<Outcome> label={t.flows.newOutcome} value={newOutcome} onChange={setNewOutcome} options={(['YES', 'NO'] as const).map((o) => ({ value: o, label: t.market.outcome[o] ?? o }))} />}
        </ReasonForm>
      )}
      {a.includes('DECLINE_ARBITRATION') && <ConfirmButton danger label={t.flows.declineArbitration} pending={refuse.isPending} error={refuse.error} onRun={() => refuse.mutate()} />}
      {a.includes('CONSENT_TO_CANCEL') && <ConfirmButton label={t.flows.consentCancel} pending={cancelConsent.isPending} error={cancelConsent.error} onRun={() => cancelConsent.mutate()} />}
    </>
  );
}
