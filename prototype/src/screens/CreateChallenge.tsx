import { useState } from 'react';
import type { Side } from '../domain/pool';
import { balance } from '../state/logic';
import { useApp } from '../state/store';
import type { ErrorCode } from '../state/types';
import { DAY } from '../state/util';
import { Empty, Seg, sideLabel, useName } from '../ui/components';
import { fmtNum, fromLocalInput, toLocalInput } from '../ui/format';
import { go, Link } from '../ui/router';

export function CreateChallenge({ cid, opponent }: { cid: string; opponent: string | null }) {
  const { s, t, tr, run, pending, lang } = useApp();
  const name = useName();
  const c = s.communities[cid];
  const others = c ? c.members.filter((id) => id !== s.actingAs) : [];
  const [opp, setOpp] = useState(opponent && others.includes(opponent) ? opponent : (others[0] ?? ''));
  const [claim, setClaim] = useState('');
  const [criteria, setCriteria] = useState('');
  const [side, setSide] = useState<Side>('yes');
  const [a, setA] = useState(50);
  const [cc, setC] = useState(50);
  const [acceptBy, setAcceptBy] = useState(toLocalInput(s.now + 2 * DAY));
  const [closeAt, setCloseAt] = useState(toLocalInput(s.now + 7 * DAY));
  const [arbiter, setArbiter] = useState('');
  const [prob, setProb] = useState(60);
  const [err, setErr] = useState<ErrorCode | null>(null);

  if (!c || !c.members.includes(s.actingAs)) {
    return (
      <div className="content single">
        <main id="main" tabIndex={-1}>
          <Empty action={<Link className="btn" to="/">{t.common.goHome}</Link>}>{t.predict.notMember}</Empty>
        </main>
      </div>
    );
  }
  const implied = a > 0 && cc > 0 ? Math.round((100 * a) / (a + cc)) : 50;

  const send = async (): Promise<void> => {
    const e = await run(
      {
        type: 'CREATE_CHALLENGE',
        draft: {
          communityId: cid, opponentId: opp, claim, criteria, side, a, c: cc, acceptDeadline: fromLocalInput(acceptBy),
          closeAt: fromLocalInput(closeAt), arbiterId: arbiter || null, probability: prob,
        },
      },
      t.challenge.sent,
    );
    setErr(e);
    if (!e) go(`/c/${cid}/ch/ch${s.seq + 1}`);
  };

  return (
    <div className="content single">
      <main id="main" tabIndex={-1} className="stack">
        <Link to={`/c/${cid}/challenges`} className="small">← {tr(c.name)}</Link>
        <h1>{t.challenge.title}</h1>
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void send(); }} noValidate>
          <div className="card stack">
            <div className="field">
              <label htmlFor="opp">{t.challenge.opponent}</label>
              <select id="opp" value={opp} onChange={(e) => setOpp(e.target.value)}>
                {others.map((id) => <option key={id} value={id}>{name(id)}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="claim">{t.challenge.claim} *</label>
              <textarea id="claim" rows={2} value={claim} onChange={(e) => setClaim(e.target.value)} placeholder={t.challenge.claimPh} aria-required="true" />
            </div>
            <div className="field">
              <label htmlFor="crit">{t.challenge.criteria}</label>
              <textarea id="crit" rows={2} value={criteria} onChange={(e) => setCriteria(e.target.value)} />
            </div>
            <div className="field">
              <span className="label">{t.challenge.side}</span>
              <Seg<Side> label={t.challenge.side} value={side} onChange={setSide} options={[{ value: 'yes', label: t.common.yes }, { value: 'no', label: t.common.no }]} />
            </div>
          </div>
          <div className="card stack">
            <div className="row" style={{ alignItems: 'flex-start' }}>
              <div className="field" style={{ flex: '1 1 160px' }}>
                <label htmlFor="ca">{t.challenge.a}</label>
                <input id="ca" type="number" inputMode="numeric" min={1} value={a} onChange={(e) => setA(Math.floor(Number(e.target.value)))} />
                <span className="hint">{t.predict.amountHint(t.points(c.settings.stakeCap), t.points(balance(s, cid, s.actingAs)))}</span>
              </div>
              <div className="field" style={{ flex: '1 1 160px' }}>
                <label htmlFor="cc">{t.challenge.c}</label>
                <input id="cc" type="number" inputMode="numeric" min={1} value={cc} onChange={(e) => setC(Math.floor(Number(e.target.value)))} />
              </div>
            </div>
            <p className="note small">
              {t.challenge.oddsExplain(t.points(a), t.points(cc))}
              <br />
              {t.challenge.implied(implied)}
            </p>
            <div className="stack-sm">
              <span className="kicker">{t.chal.previewFull}</span>
              <div className="figures three">
                <div className="figure-tile"><span className="k">{t.chal.youPut}</span><span className="v">{fmtNum(a, lang)}</span><span className="d">{t.points(a)}</span></div>
                <div className="figure-tile"><span className="k">{t.chal.youGross}</span><span className="v">{fmtNum(a + cc, lang)}</span><span className="d">{t.figures.ifWins(sideLabel(t, side))}</span></div>
                <div className="figure-tile"><span className="k">{t.chal.youNet}</span><span className="v">+{fmtNum(cc, lang)}</span><span className="d">{t.figures.ifWins(sideLabel(t, side))}</span></div>
              </div>
            </div>
            <p className="small muted">{t.challenge.partialMatchingNote}</p>
            <div className="field">
              <label htmlFor="cprob">{t.challenge.probability} <span className="muted small">({t.common.optional})</span></label>
              <div className="row" style={{ flexWrap: 'nowrap' }}>
                <input id="cprob" type="range" min={1} max={99} value={prob} onChange={(e) => setProb(Number(e.target.value))} />
                <output htmlFor="cprob" className="num">{prob}%</output>
              </div>
            </div>
          </div>
          <div className="card stack">
            <div className="row" style={{ alignItems: 'flex-start' }}>
              <div className="field" style={{ flex: '1 1 200px' }}>
                <label htmlFor="acc">{t.challenge.acceptBy}</label>
                <input id="acc" type="datetime-local" value={acceptBy} onChange={(e) => setAcceptBy(e.target.value)} />
              </div>
              <div className="field" style={{ flex: '1 1 200px' }}>
                <label htmlFor="ccl">{t.challenge.closeAt}</label>
                <input id="ccl" type="datetime-local" value={closeAt} onChange={(e) => setCloseAt(e.target.value)} />
              </div>
            </div>
            <div className="field">
              <label htmlFor="arb">{t.challenge.arbiter}</label>
              <select id="arb" value={arbiter} onChange={(e) => setArbiter(e.target.value)} aria-describedby="arb-h">
                <option value="">{t.challenge.noArbiter}</option>
                {others.filter((id) => id !== opp).map((id) => <option key={id} value={id}>{name(id)}</option>)}
              </select>
              <span id="arb-h" className="hint">{t.challenge.arbiterHint}</span>
            </div>
          </div>
          {err && <p className="err" role="alert">{t.errors[err]}</p>}
          <button type="submit" className="btn" disabled={pending}>{pending ? t.common.saving : t.challenge.send}</button>
        </form>
      </main>
    </div>
  );
}
