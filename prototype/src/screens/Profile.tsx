import { economicBoard, forecastBoard } from '../state/selectors';
import { useApp } from '../state/store';
import { Avatar, Empty, sideLabel } from '../ui/components';
import { fmtDay, fmtDec, fmtSigned } from '../ui/format';
import { Link } from '../ui/router';

export function Profile({ uid }: { uid: string }) {
  const { s, t, tr, lang } = useApp();
  const m = s.members[uid];
  if (!m) {
    return (
      <div className="content single">
        <main id="main" tabIndex={-1}>
          <Empty action={<Link className="btn" to="/">{t.common.goHome}</Link>}>{t.common.notFound}</Empty>
        </main>
      </div>
    );
  }
  const communities = Object.values(s.communities).filter((c) => c.members.includes(uid));
  const resolved = Object.values(s.markets).filter((x) => x.resolverId === uid && x.settlement && x.resolution?.proposedBy === uid);
  const overturned = resolved.filter((x) => x.resolution?.dispute?.decision && x.resolution.dispute.decision !== x.resolution.outcome).length;
  const voidedCh = Object.values(s.challenges).filter((c) => (c.terms.proposer === uid || c.terms.opponent === uid) && c.book.state === 'VOID_EVENT' && c.proposal?.response === 'disagreed').length;
  const history = Object.values(s.markets)
    .filter((x) => x.settlement && x.predictions.some((p) => p.memberId === uid) && x.visibility === 'open')
    .sort((a, b) => (b.settlement?.at ?? 0) - (a.settlement?.at ?? 0))
    .slice(0, 8);

  return (
    <div className="content single">
      <main id="main" tabIndex={-1} className="stack">
        <div className="row">
          <Avatar id={uid} size="lg" />
          <div>
            <span className="kicker">{t.profile.title}</span>
            <h1>{m.name}{uid === s.actingAs ? ` (${t.common.you})` : ''}</h1>
          </div>
        </div>
        <p className="note small">{t.profile.separateNote}</p>
        {communities.map((c) => {
          const e = economicBoard(s, c.id).find((r) => r.memberId === uid);
          const f = forecastBoard(s, c.id).find((r) => r.memberId === uid);
          return (
            <section key={c.id} className="card stack-sm" aria-label={tr(c.name)}>
              <Link to={`/c/${c.id}`} className="question">{tr(c.name)}</Link>
              <div className="row" style={{ alignItems: 'stretch' }}>
                <div className="card flat tight" style={{ flex: '1 1 200px' }}>
                  <span className="kicker">{t.profile.results}</span>
                  <div className="big-figure" style={{ color: (e?.net ?? 0) >= 0 ? 'var(--yes)' : 'var(--no)' }}>{fmtSigned(e?.net ?? 0, lang)}</div>
                  <span className="small muted">{t.boards.markets}: <span className="num">{e?.settledCount ?? 0}</span></span>
                </div>
                <div className="card flat tight" style={{ flex: '1 1 200px' }}>
                  <span className="kicker">{t.profile.forecasting}</span>
                  <div className="big-figure">{f && f.status !== 'unranked' && f.meanBrier !== null ? fmtDec(f.meanBrier, 3, lang) : '—'}</div>
                  <span className="small muted">
                    {f?.status === 'unranked' ? t.boards.unranked(f.n) : <>n = <span className="num">{f?.n ?? 0}</span> · {f?.tier ? t.boards.tiers[f.tier] : ''} {f?.status === 'provisional' ? `(${t.boards.provisional})` : ''}</>}
                  </span>
                </div>
              </div>
            </section>
          );
        })}
        <section className="card stack-sm">
          <h2>{t.profile.resolverRecord}</h2>
          <p className="small">{t.profile.resolved(resolved.length)} · {t.profile.overturned(overturned)}</p>
          <p className="small">{t.profile.voidedChallenges(voidedCh)}</p>
        </section>
        <section aria-labelledby="ph">
          <h2 id="ph" className="section-title">{t.profile.history}</h2>
          {history.length === 0 ? <p className="small muted">{t.profile.noHistory}</p> : (
            <div className="table-wrap">
              <table className="board">
                <tbody>
                  {history.map((x) => {
                    const p = x.predictions.find((q) => q.memberId === uid);
                    const net = p ? (x.settlement?.payouts[uid] ?? 0) - p.stake : 0;
                    return (
                      <tr key={x.id}>
                        <td className="small num">{fmtDay(x.settlement?.at ?? x.closeAt, lang)}</td>
                        <td><Link to={`/c/${x.communityId}/m/${x.id}`}>{tr(x.question)}</Link></td>
                        <td>{p && <span className={`pill ${p.side}`}>{sideLabel(t, p.side)}</span>}</td>
                        <td className="r num">{p?.probability === null || !p ? '—' : `${p.probability}%`}</td>
                        <td className="r num" style={{ color: net > 0 ? 'var(--yes)' : net < 0 ? 'var(--no)' : undefined }}>{fmtSigned(net, lang)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
