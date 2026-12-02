import { useState } from 'react';
import { atRiskFor, impliedProbability } from '../domain/challenge';
import type { Resolution, Side } from '../domain/pool';
import { balance, challengeStatus, CHALLENGE_RESPONSE_WINDOW, type EvidenceDraft } from '../state/logic';
import { useApp } from '../state/store';
import type { Challenge } from '../state/types';
import { Avatar, Empty, Seg, sideLabel, Stamp, useName } from '../ui/components';
import { fmtDate, fmtYap } from '../ui/format';
import { YapInput } from './Wallet';

/** 0.01 YAP: the minimum stake and the accept slider's step. */
const MIN_STEP = 10_000;
import { Link } from '../ui/router';
import { EvidenceEditor, EvidenceList } from './Market';

export function ChallengeScreen({ cid, chid }: { cid: string; chid: string }) {
  const { s, t, tr, lang } = useApp();
  const name = useName();
  const ch = s.challenges[chid];
  const c = s.communities[cid];
  if (!ch || !c) {
    return (
      <div className="content single">
        <main id="main" tabIndex={-1}>
          <Empty action={<Link className="btn" to="/">{t.common.goHome}</Link>}>{t.common.notFound}</Empty>
        </main>
      </div>
    );
  }
  const st = challengeStatus(s, ch);
  const other: Side = ch.terms.side === 'yes' ? 'no' : 'yes';
  return (
    <div className="content">
      <main id="main" tabIndex={-1} className="stack">
        <Link to={`/c/${cid}/challenges`} className="small">← {tr(c.name)}</Link>
        <span className="kicker">{t.chal.friendly}</span>
        <h1 className="question big">{tr(ch.claim)}</h1>
        <div className="row">
          <span className="pill warn">{t.challenge.states[st]}</span>
          {(st === 'settled' || st === 'void' || st === 'cancelled') && <ResultStamp ch={ch} />}
        </div>
        <section className="card stack" aria-label={`${name(ch.terms.proposer)} ${t.challenge.vs} ${name(ch.terms.opponent)}`}>
          <div className="faceoff">
            <div className={`party ${ch.terms.side}`}>
              <Avatar id={ch.terms.proposer} size="lg" />
              <b>{name(ch.terms.proposer)}</b>
              <span className={`pill ${ch.terms.side}`}>{t.chal.says(sideLabel(t, ch.terms.side))}</span>
              <span className="small muted">{t.chal.putsIn}</span>
              <span className="stake">{t.yap(ch.terms.a)}</span>
            </div>
            <span className="vs">{t.challenge.vs}</span>
            <div className={`party ${other}`}>
              <Avatar id={ch.terms.opponent} size="lg" />
              <b>{name(ch.terms.opponent)}</b>
              <span className={`pill ${other}`}>{t.chal.says(sideLabel(t, other))}</span>
              <span className="small muted">{ch.book.filled ? t.chal.putIn : t.chal.asksUpTo}</span>
              <span className="stake">{t.yap(ch.book.filled || ch.terms.c)}</span>
              {!ch.book.filled && <span className="small muted">{t.chal.waiting}</span>}
            </div>
          </div>
          {ch.book.filled > 0 ? (
            <div className="figures three">
              <div className="figure-tile">
                <span className="k">{t.chal.matched}</span>
                <span className="v">{fmtYap(ch.book.atRisk, lang)} ↔ {fmtYap(ch.book.filled, lang)}</span>
                <span className="d">{name(ch.terms.proposer)} ↔ {name(ch.terms.opponent)}</span>
              </div>
              <div className="figure-tile">
                <span className="k">{t.chal.returnedTo(name(ch.terms.proposer))}</span>
                <span className="v">{fmtYap(ch.terms.a - ch.book.atRisk, lang)}</span>
                <span className="d">{t.challenge.reviewReturned}</span>
              </div>
              <div className="figure-tile">
                <span className="k">{t.chal.pot}</span>
                <span className="v">{fmtYap(ch.book.atRisk + ch.book.filled, lang)}</span>
                <span className="d">{t.yap(ch.book.atRisk + ch.book.filled)}</span>
              </div>
            </div>
          ) : (
            <p className="small">
              {s.actingAs === ch.terms.proposer ? t.challenge.implied(Math.round(100 * impliedProbability(ch.terms))) : t.challenge.impliedFor(name(ch.terms.proposer), Math.round(100 * impliedProbability(ch.terms)))}{' '}
              <span className="muted">{t.challenge.partialMatchingNote}</span>
            </p>
          )}
        </section>
        <Actions ch={ch} />
      </main>
      <aside className="rail">
        <section className="card stack-sm">
          <h2>{t.market.rules}</h2>
          <dl className="kv small">
            <dt>{t.challenge.criteria}</dt>
            <dd>{tr(ch.criteria) || '—'}</dd>
            <dt>{t.time.acceptBy}</dt>
            <dd className="num">{fmtDate(ch.acceptDeadline, lang)}</dd>
            <dt>{t.challenge.closeAt}</dt>
            <dd className="num">{fmtDate(ch.closeAt, lang)}</dd>
            <dt>{t.challenge.referee}</dt>
            <dd>{ch.arbiterId ? name(ch.arbiterId) : t.challenge.noArbiter}</dd>
          </dl>
          <p className="small muted">{t.challenge.arbiterHint}</p>
        </section>
      </aside>
    </div>
  );
}

function ResultStamp({ ch }: { ch: Challenge }) {
  const { t } = useApp();
  const name = useName();
  if (ch.book.state === 'SETTLED') {
    const winner = ch.book.resolution === ch.terms.side ? ch.terms.proposer : ch.terms.opponent;
    return <Stamp kind={ch.book.resolution === 'yes' ? 'yes' : 'no'}>{`${t.challenge.states.settled} · ${name(winner)}`}</Stamp>;
  }
  return <Stamp kind="void">{t.challenge.states.void}</Stamp>;
}

function Actions({ ch }: { ch: Challenge }) {
  const { s, t, run, pending, lang } = useApp();
  const name = useName();
  const st = challengeStatus(s, ch);
  const me = s.actingAs;
  const isProposer = me === ch.terms.proposer;
  const isOpponent = me === ch.terms.opponent;
  const party = isProposer || isOpponent;

  if (st === 'open' && isOpponent) return <AcceptPanel ch={ch} />;
  if (st === 'open' && isProposer) {
    return (
      <section className="card stack-sm">
        <p>{t.challenge.states.open}</p>
        <button type="button" className="btn ghost" disabled={pending} onClick={() => void run({ type: 'WITHDRAW_CHALLENGE', challengeId: ch.id }, t.challenge.withdrawn)}>{t.challenge.withdraw}</button>
      </section>
    );
  }
  if (st === 'running') {
    const asked = ch.book.cancelConsents.includes(me);
    return (
      <section className="card stack-sm">
        <p>{t.challenge.states.running} · {t.challenge.closeAt} <span className="num">{fmtDate(ch.closeAt, lang)}</span></p>
        {party && (
          <>
            <p className="small muted">{t.challenge.mutualCancelHint}</p>
            {asked ? <p className="small">{t.challenge.mutualWaiting}</p> : (
              <button type="button" className="btn ghost small" disabled={pending} onClick={() => void run({ type: 'CANCEL_CONSENT', challengeId: ch.id })}>{t.challenge.mutualCancel}</button>
            )}
          </>
        )}
      </section>
    );
  }
  if (st === 'awaiting_outcome' && party) return <ProposeOutcome ch={ch} />;
  if (st === 'awaiting_response' && ch.proposal) {
    const p = ch.proposal;
    const responder = p.by === ch.terms.proposer ? ch.terms.opponent : ch.terms.proposer;
    return (
      <section className="card stack">
        <h2>{t.challenge.respondTitle(name(p.by), sideLabel(t, p.outcome))}</h2>
        <EvidenceList items={p.evidence} />
        <p className="small muted">{t.challenge.proposeHint} ({fmtDate(p.at + CHALLENGE_RESPONSE_WINDOW, lang)})</p>
        {me === responder && (
          <>
            {!ch.arbiterId && <p className="note warn small">{t.challenge.disagreeNoArbiter}</p>}
            <div className="row">
              <button type="button" className="btn" disabled={pending} onClick={() => void run({ type: 'RESPOND_CHALLENGE', challengeId: ch.id, response: 'confirmed' })}>{t.challenge.confirmOutcome}</button>
              <button type="button" className="btn ghost" disabled={pending} onClick={() => void run({ type: 'RESPOND_CHALLENGE', challengeId: ch.id, response: 'disagreed' })}>{t.challenge.disagree}</button>
            </div>
          </>
        )}
      </section>
    );
  }
  if (st === 'disagreed') {
    return (
      <section className="card stack-sm">
        <h2>{t.challenge.states.disagreed}</h2>
        {ch.proposal && <EvidenceList items={ch.proposal.evidence} />}
        {me === ch.arbiterId ? (
          <>
            <h3>{t.challenge.arbiterTitle}</h3>
            <p className="small muted">{t.challenge.arbiterHint2}</p>
            <div className="row">
              {(['yes', 'no', 'INVALID'] as Resolution[]).map((r) => (
                <button key={r} type="button" className={`btn ${r === 'yes' ? 'yes' : r === 'no' ? 'no' : 'ghost'}`} disabled={pending} onClick={() => void run({ type: 'ARBITER_DECIDE', challengeId: ch.id, decision: r }, t.dispute.decided)}>
                  {sideLabel(t, r)}
                </button>
              ))}
            </div>
          </>
        ) : (
          <p className="small">{t.challenge.referee}: {name(ch.arbiterId)}</p>
        )}
      </section>
    );
  }
  if (st === 'settled' || st === 'void' || st === 'cancelled' || st === 'declined' || st === 'withdrawn' || st === 'expired') {
    return (
      <section className="card stack-sm">
        <h2>{t.settlement.title}</h2>
        <table className="board">
          <tbody>
            {[ch.terms.proposer, ch.terms.opponent].map((id) => {
              const put = id === ch.terms.proposer ? ch.terms.a : ch.book.filled;
              const back = ch.book.released[id] ?? 0;
              return (
                <tr key={id} className={id === me ? 'me' : ''}>
                  <td><span className="who"><Avatar id={id} />{name(id)}</span></td>
                  <td className="r num">−{fmtYap(put, lang)}</td>
                  <td className="r num">+{fmtYap(back, lang)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {st === 'void' && <p className="small muted">{t.settlement.eventVoid}</p>}
      </section>
    );
  }
  return null;
}

function AcceptPanel({ ch }: { ch: Challenge }) {
  const { s, t, run, pending, lang } = useApp();
  const name = useName();
  const max = Math.min(ch.terms.c, balance(s, s.actingAs));
  const [amount, setAmount] = useState(Math.max(MIN_STEP, max));
  const [reviewing, setReviewing] = useState(false);
  const [prob, setProb] = useState(30);
  const A = atRiskFor(ch.terms, amount);
  const back = ch.terms.a - A;
  const pot = A + amount;
  const tooSmall = A < 1 || amount < MIN_STEP;
  const other: Side = ch.terms.side === 'yes' ? 'no' : 'yes';
  const accept = (): void => {
    void run({ type: 'ACCEPT_CHALLENGE', challengeId: ch.id, amount, probability: prob }, t.challenge.accepted);
  };
  return (
    <section className="card accent stack" aria-labelledby="acc-h">
      <h2 id="acc-h">{t.challenge.offer(name(ch.terms.proposer))}</h2>
      <p>{t.challenge.theyBack(name(ch.terms.proposer), sideLabel(t, ch.terms.side))} · {t.challenge.youBack(sideLabel(t, other))}</p>
      {!reviewing ? (
        <>
          <div className="field">
            <label htmlFor="acc-amt">{t.challenge.acceptAmount}</label>
            <div className="row" style={{ flexWrap: 'nowrap' }}>
              <input id="acc-amt-range" type="range" min={MIN_STEP} max={ch.terms.c} step={MIN_STEP} value={amount} onChange={(e) => setAmount(Number(e.target.value))} aria-label={t.challenge.acceptAmount} />
              <YapInput id="acc-amt" value={amount} onChange={setAmount} max={ch.terms.c} />
            </div>
            <div className="chips">
              {[0.25, 0.5, 1].map((f) => {
                const v = Math.max(MIN_STEP, Math.round((ch.terms.c * f) / MIN_STEP) * MIN_STEP);
                return <button key={f} type="button" className="chip" aria-pressed={amount === v} onClick={() => setAmount(v)}>{fmtYap(v, lang)}</button>;
              })}
            </div>
          </div>
          <div className="stack-sm" aria-live="polite">
            {tooSmall ? (
              <span className="err">{t.challenge.acceptTooSmall}</span>
            ) : (
              <>
                <div className="figures three">
                  <div className="figure-tile">
                    <span className="k">{t.chal.youPut}</span>
                    <span className="v">{fmtYap(amount, lang)}</span>
                    <span className="d">{t.yap(amount)}</span>
                  </div>
                  <div className="figure-tile">
                    <span className="k">{t.chal.youGross}</span>
                    <span className="v">{fmtYap(pot, lang)}</span>
                    <span className="d">{t.figures.ifWins(sideLabel(t, other))}</span>
                  </div>
                  <div className="figure-tile">
                    <span className="k">{t.chal.youNet}</span>
                    <span className="v">+{fmtYap(A, lang)}</span>
                    <span className="d">{t.figures.ifWins(sideLabel(t, other))}</span>
                  </div>
                </div>
                <p className="small">{amount === ch.terms.c ? t.challenge.acceptFull : t.challenge.acceptPartial(t.yap(A), t.yap(back))}</p>
              </>
            )}
          </div>
          <div className="field">
            <label htmlFor="acc-prob">{t.challenge.probabilityAcceptor} <span className="muted small">({t.common.optional})</span></label>
            <div className="row" style={{ flexWrap: 'nowrap' }}>
              <input id="acc-prob" type="range" min={1} max={99} value={prob} onChange={(e) => setProb(Number(e.target.value))} />
              <output htmlFor="acc-prob" className="num">{prob}%</output>
            </div>
          </div>
          <div className="row sticky-action">
            {s.proto.challengeAccept === 'review' ? (
              <button type="button" className="btn" disabled={tooSmall} onClick={() => setReviewing(true)}>{t.challenge.review}</button>
            ) : (
              <button type="button" className="btn" disabled={tooSmall || pending} onClick={accept}>{pending ? t.common.saving : t.challenge.accept}</button>
            )}
            <button type="button" className="btn ghost" disabled={pending} onClick={() => void run({ type: 'DECLINE_CHALLENGE', challengeId: ch.id }, t.challenge.declined)}>{t.challenge.decline}</button>
          </div>
        </>
      ) : (
        <div className="stack">
          <h3>{t.challenge.reviewTitle}</h3>
          <dl className="kv">
            <dt>{t.challenge.reviewYouPut}</dt>
            <dd className="num">{t.yap(amount)}</dd>
            <dt>{t.challenge.reviewTheyRisk}</dt>
            <dd className="num">{t.yap(A)}</dd>
            <dt>{t.challenge.reviewReturned}</dt>
            <dd className="num">{t.yap(back)}</dd>
            <dt>{t.challenge.reviewPot}</dt>
            <dd className="num"><b>{t.yap(pot)}</b></dd>
          </dl>
          <div className="row">
            <button type="button" className="btn" disabled={pending} onClick={accept}>{pending ? t.common.saving : t.challenge.confirm}</button>
            <button type="button" className="btn ghost" onClick={() => setReviewing(false)}>{t.common.back}</button>
          </div>
        </div>
      )}
    </section>
  );
}

function ProposeOutcome({ ch }: { ch: Challenge }) {
  const { t, run, pending } = useApp();
  const [outcome, setOutcome] = useState<Resolution>(ch.terms.side);
  const [evidence, setEvidence] = useState<EvidenceDraft[]>([]);
  return (
    <section className="card stack">
      <h2>{t.challenge.proposeTitle}</h2>
      <p className="small muted">{t.challenge.proposeHint}</p>
      <Seg<Resolution> label={t.resolve.outcome} value={outcome} onChange={setOutcome}
        options={[{ value: 'yes', label: t.common.yes }, { value: 'no', label: t.common.no }, { value: 'INVALID', label: t.resolve.invalid }]} />
      <EvidenceEditor items={evidence} onChange={setEvidence} />
      <button type="button" className="btn" disabled={pending} onClick={() => void run({ type: 'PROPOSE_CHALLENGE', challengeId: ch.id, outcome, evidence }, t.challenge.proposed)}>
        {t.challenge.propose}
      </button>
    </section>
  );
}
