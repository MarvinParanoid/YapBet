import { Fragment, useState } from 'react';
import { balance, challengeStatus, marketStatus } from '../state/logic';
import { economicBoard, forecastBoard, tasksFor } from '../state/selectors';
import { useApp } from '../state/store';
import type { Challenge, Community, Visibility } from '../state/types';
import { DAY } from '../state/util';
import { Avatar, AvatarStack, CommunityBadge, Empty, Yap, Seg, sideLabel, useName } from '../ui/components';
import { communityStats } from '../state/selectors';
import { YapInput } from './Wallet';
import { fmtYap, fmtDate, fmtDec, fmtRel, fmtYapSigned } from '../ui/format';
import { Link } from '../ui/router';
import { TaskList } from './Home';
import { ActivityFeed, Balance, MarketRow } from './parts';

type Tab = 'markets' | 'challenges' | 'boards' | 'members' | 'points' | 'settings';
type Filter = 'open' | 'closing' | 'resolving' | 'resolved' | 'mine';

export function CommunityScreen({ cid, tab }: { cid: string; tab: Tab }) {
  const { s, t, tr } = useApp();
  const c = s.communities[cid];
  if (!c) {
    return (
      <div className="content single">
        <main id="main" tabIndex={-1}>
          <Empty action={<Link className="btn" to="/">{t.common.goHome}</Link>}>{t.common.notFound}</Empty>
        </main>
      </div>
    );
  }
  const member = c.members.includes(s.actingAs);
  const tabs: Tab[] = ['markets', 'challenges', 'boards', 'members', 'points', 'settings'];

  return (
    <div className="content">
      <main id="main" tabIndex={-1} className="stack">
        <header className="stack-sm">
          <div className="row between" style={{ alignItems: 'flex-start' }}>
            <div className="chead">
              <CommunityBadge c={c} size="lg" />
              <div className="stack-sm" style={{ gap: 4 }}>
                <h1>{tr(c.name)}</h1>
                <span className="muted">{tr(c.tagline)}</span>
                <Link to={`/c/${cid}/members`} className="who small" style={{ color: 'var(--muted)', textDecoration: 'none' }}>
                  <AvatarStack ids={c.members} size="sm" max={6} />
                  {t.common.members(c.members.length)}
                </Link>
              </div>
            </div>
            {member && (
              <Link to="/wallet" className="chead-balance" style={{ textAlign: 'right', textDecoration: 'none', color: 'inherit' }}>
                <span className="kicker">{t.community.balance}</span>
                <div className="big-figure"><Balance cid={cid} /></div>
              </Link>
            )}
          </div>
          <Stats cid={cid} />
          {member && (
            <div className="row">
              <Link className="btn" to={`/c/${cid}/new-market`}>+ {t.community.newMarket}</Link>
              {c.settings.allowChallenges && <Link className="btn ghost" to={`/c/${cid}/new-challenge`}>⚔ {t.community.newChallenge}</Link>}
            </div>
          )}
          {!member && (
            <p className="note warn">
              {t.predict.notMember} <Link to={`/join/${c.inviteCode}`}>{t.home.openInvite}</Link>
            </p>
          )}
        </header>
        <nav className="tabs" aria-label={tr(c.name)}>
          {tabs.map((x) => (
            <Link key={x} to={`/c/${cid}/${x}`} aria-current={tab === x ? 'page' : undefined}>
              {t.community.tabs[x]}
            </Link>
          ))}
        </nav>
        {tab === 'markets' && <Feed c={c} />}
        {tab === 'challenges' && <ChallengeList c={c} />}
        {tab === 'boards' && <Boards c={c} />}
        {tab === 'members' && <Members c={c} />}
        {tab === 'points' && <PointsHistory c={c} />}
        {tab === 'settings' && <Settings c={c} />}
      </main>
      <aside className="rail" aria-label={t.community.thisWeek}>
        <section className="card">
          <h2 className="section-title">{t.home.waiting}</h2>
          <TaskList tasks={tasksFor(s, s.actingAs, cid)} />
        </section>
        <section className="card stack-sm" aria-labelledby="act-h">
          <h2 id="act-h">{t.social.activity}</h2>
          <ActivityFeed cid={cid} />
          <p className="small muted">{t.social.activityHiddenNote}</p>
        </section>
        <section className="card stack-sm">
          <h2>{t.community.houseRules}</h2>
          <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
            {c.houseRules.map((r, i) => <li key={i}>{tr(r)}</li>)}
          </ul>
          {c.members.length < 4 && <p className="note small">{t.community.smallCommunity}</p>}
        </section>
      </aside>
    </div>
  );
}

function Feed({ c }: { c: Community }) {
  const { s, t } = useApp();
  const [filter, setFilter] = useState<Filter>('open');
  const all = Object.values(s.markets).filter((m) => m.communityId === c.id && !m.archived);
  const pick = (f: Filter) =>
    all.filter((m) => {
      const st = marketStatus(s, m);
      if (f === 'open') return st === 'open';
      if (f === 'closing') return st === 'open' && m.closeAt - s.now < 3 * DAY;
      if (f === 'resolving') return st === 'closed' || st === 'proposed' || st === 'disputed';
      if (f === 'resolved') return st === 'settled' || st === 'cancelled';
      return m.predictions.some((p) => p.memberId === s.actingAs) || m.creatorId === s.actingAs || m.resolverId === s.actingAs;
    });
  const list = pick(filter).sort((a, b) => (filter === 'resolved' ? b.createdAt - a.createdAt : a.closeAt - b.closeAt));
  const archived = Object.values(s.markets).filter((m) => m.communityId === c.id && m.archived).length;
  const filters: Filter[] = ['open', 'closing', 'resolving', 'resolved', 'mine'];
  const liveChallenges = Object.values(s.challenges)
    .filter((x) => x.communityId === c.id && ['open', 'running', 'awaiting_outcome', 'awaiting_response', 'disagreed'].includes(challengeStatus(s, x)))
    .sort((a, b) => b.createdAt - a.createdAt);
  return (
    <section className="stack-sm">
      {liveChallenges.length > 0 && (
        <div className="stack-sm" aria-labelledby="lc-h">
          <div className="row between">
            <h2 id="lc-h">⚔ {t.social.challengesTitle}</h2>
            <Link to={`/c/${c.id}/challenges`} className="small">{t.social.seeAll}</Link>
          </div>
          <ul className="mlist">{liveChallenges.slice(0, 2).map((ch) => <ChallengeCard key={ch.id} ch={ch} />)}</ul>
        </div>
      )}
      <div className="seg" role="group" aria-label={t.feed.filterLabel}>
        {filters.map((f) => (
          <button key={f} type="button" aria-pressed={filter === f} onClick={() => setFilter(f)}>
            {t.feed.filters[f]} <span className="num muted">{pick(f).length}</span>
          </button>
        ))}
      </div>
      {list.length === 0 ? (
        <Empty action={filter === 'open' && c.members.includes(s.actingAs) ? <Link className="btn" to={`/c/${c.id}/new-market`}>{t.feed.startOne}</Link> : undefined}>
          {t.feed.empty[filter]}
        </Empty>
      ) : (
        <ul className="mlist">
          {list.map((m) => <MarketRow key={m.id} m={m} />)}
        </ul>
      )}
      {filter === 'resolved' && archived > 0 && <p className="small muted">{t.feed.history(archived)}</p>}
    </section>
  );
}

export function ChallengeCard({ ch }: { ch: Challenge }) {
  const { s, t, tr, lang } = useApp();
  const name = useName();
  const st = challengeStatus(s, ch);
  const settled = st === 'settled' || st === 'void' || st === 'cancelled' || st === 'declined' || st === 'withdrawn' || st === 'expired';
  return (
    <li className="mcard">
      <div>
        <div className="byline">
          <span className="mini-face"><Avatar id={ch.terms.proposer} size="sm" /><span className={`pill ${ch.terms.side}`}>{sideLabel(t, ch.terms.side)}</span></span>
          <span>{t.challenge.vs}</span>
          <span className="mini-face"><Avatar id={ch.terms.opponent} size="sm" /><span className={`pill ${ch.terms.side === 'yes' ? 'no' : 'yes'}`}>{sideLabel(t, ch.terms.side === 'yes' ? 'no' : 'yes')}</span></span>
          <span>{name(ch.terms.proposer)} · {name(ch.terms.opponent)}</span>
        </div>
        <Link className="question" to={`/c/${ch.communityId}/ch/${ch.id}`}>{tr(ch.claim)}</Link>
        <div className="meta">
          <span className={`pill ${settled ? 'void' : st === 'open' || st === 'awaiting_response' || st === 'disagreed' ? 'warn' : 'live'}`}>{t.challenge.states[st]}</span>
          {st === 'open' && <span>{t.time.acceptBy} {fmtRel(ch.acceptDeadline, s.now, lang)}</span>}
          {st === 'open' && ch.terms.opponent === s.actingAs && <span className="pill live">{t.tasks.accept_challenge}</span>}
        </div>
      </div>
      <div className="figure small">
        <span className="num">
          {ch.book.filled ? t.challenge.matched(t.yap(ch.book.atRisk), t.yap(ch.book.filled)) : t.challenge.stakeLine(t.yap(ch.terms.a), t.yap(ch.terms.c))}
        </span>
        {ch.book.filled > 0 && ch.terms.a - ch.book.atRisk > 0 && <span className="muted">{t.challenge.released(t.yap(ch.terms.a - ch.book.atRisk))}</span>}
      </div>
    </li>
  );
}

function ChallengeList({ c }: { c: Community }) {
  const { s, t } = useApp();
  const list = Object.values(s.challenges).filter((x) => x.communityId === c.id).sort((a, b) => b.createdAt - a.createdAt);
  if (!list.length) {
    return (
      <Empty action={<Link className="btn" to={`/c/${c.id}/new-challenge`}>{t.community.newChallenge}</Link>}>
        {t.challenge.empty} {t.challenge.emptyHint}
      </Empty>
    );
  }
  return <ul className="mlist">{list.map((ch) => <ChallengeCard key={ch.id} ch={ch} />)}</ul>;
}

export function Boards({ c }: { c: Community }) {
  const { s, t, lang } = useApp();
  const name = useName();
  const [kind, setKind] = useState<'economic' | 'forecasting'>('economic');
  const econ = economicBoard(s, c.id);
  const fc = forecastBoard(s, c.id);
  return (
    <section className="stack-sm" aria-labelledby="boards-h">
      <div className="row between">
        <h2 id="boards-h">{t.boards.title}</h2>
        <span className="small muted">{t.boards.season}</span>
      </div>
      <Seg<'economic' | 'forecasting'> label={t.boards.switchLabel} value={kind} onChange={setKind}
        options={[{ value: 'economic', label: t.boards.economic }, { value: 'forecasting', label: t.boards.forecasting }]} />
      {kind === 'economic' ? (
        <>
          <p className="small muted">{t.boards2.resultsPlain}</p>
          {econ.every((r) => r.settledCount === 0) ? (
            <Empty>{t.boards.emptyEconomic}</Empty>
          ) : (
            <div className="table-wrap">
              <table className="board">
                <caption className="sr-only">{t.boards.economic}</caption>
                <thead>
                  <tr>
                    <th scope="col">{t.boards.rank}</th>
                    <th scope="col">{t.boards.member}</th>
                    <th scope="col" className="r">{t.boards.net}</th>
                    <th scope="col" className="r">{t.boards.markets}</th>
                    <th scope="col" className="r">{t.boards.staked}</th>
                  </tr>
                </thead>
                <tbody>
                  {econ.map((r, i) => (
                    <tr key={r.memberId} className={r.memberId === s.actingAs ? 'me' : ''}>
                      <td className="num">{i + 1}</td>
                      <td><Link to={`/u/${r.memberId}`} className="who"><Avatar id={r.memberId} />{name(r.memberId)}</Link></td>
                      <td className="r num" style={{ color: r.net > 0 ? 'var(--yes)' : r.net < 0 ? 'var(--no)' : undefined }}>{fmtYapSigned(r.net, lang)}</td>
                      <td className="r num">{r.settledCount}</td>
                      <td className="r num">{r.staked}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      ) : (
        <>
          <p className="small">{t.boards2.forecastPlain}</p>
          <p className="small muted">{t.boards2.thresholds}</p>
          <div className="table-wrap">
            <table className="board">
              <caption className="sr-only">{t.boards.forecasting}</caption>
              <thead>
                <tr>
                  <th scope="col">{t.boards.rank}</th>
                  <th scope="col">{t.boards.member}</th>
                  <th scope="col" className="r">{t.boards.brier}</th>
                  <th scope="col">{t.boards2.accuracy}</th>
                  <th scope="col" className="r">{t.boards.n}</th>
                  <th scope="col">{t.boards.tier}</th>
                  <th scope="col" className="r"><abbr title={t.boards.vsGroupHint}>{t.boards.vsGroup}</abbr></th>
                </tr>
              </thead>
              <tbody>
                {fc.map((r, i) => (
                  <Fragment key={r.memberId}>
                  {r.status === 'unranked' && fc[i - 1]?.status !== 'unranked' && (
                    <tr className="sep"><td colSpan={7}>{t.boards2.unrankedSep}</td></tr>
                  )}
                  <tr className={r.memberId === s.actingAs ? 'me' : ''}>
                    <td className="num">{r.status === 'unranked' ? '—' : i + 1}</td>
                    <td><Link to={`/u/${r.memberId}`} className="who"><Avatar id={r.memberId} />{name(r.memberId)}</Link></td>
                    <td className="r num">{r.status === 'unranked' || r.meanBrier === null ? '—' : fmtDec(r.meanBrier, 3, lang)}</td>
                    <td>{r.status === 'unranked' || r.meanBrier === null ? '' : <span className="meter" role="img" aria-label={`${t.boards2.accuracy}: ${Math.round(100 * Math.max(0, 1 - r.meanBrier / 0.25))}%`}><span style={{ width: `${Math.round(100 * Math.max(0, 1 - r.meanBrier / 0.25))}%` }} /></span>}</td>
                    <td className="r num">{r.n}</td>
                    <td>
                      {r.status === 'unranked' ? (
                        <span className="small muted">{t.boards.unranked(r.n)}</span>
                      ) : (
                        <span className="row" style={{ gap: 4 }}>
                          {r.tier && t.boards.tiers[r.tier]}
                          {r.status === 'provisional' && <span className="pill">{t.boards.provisional}</span>}
                        </span>
                      )}
                    </td>
                    <td className="r num">{r.vsGroup === null || r.status === 'unranked' ? '—' : `${r.vsGroup > 0 ? '+' : r.vsGroup < 0 ? '−' : ''}${fmtDec(Math.abs(r.vsGroup), 3, lang)}`}</td>
                  </tr>
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          <p className="small muted">{t.boards.twoPersonNote}</p>
        </>
      )}
    </section>
  );
}

function Members({ c }: { c: Community }) {
  const { s, t } = useApp();
  const name = useName();
  return (
    <section className="stack-sm">
      <ul className="mlist">
        {c.members.map((id) => (
          <li key={id} className="mrow" style={{ gridTemplateColumns: '1fr auto' }}>
            <Link to={`/u/${id}`} className="who"><Avatar id={id} />{name(id)} {c.admins.includes(id) && <span className="pill">{t.common.admin}</span>}</Link>
            {id !== s.actingAs && c.members.includes(s.actingAs) && c.settings.allowChallenges && (
              <Link className="btn ghost small" to={`/c/${c.id}/new-challenge?opponent=${id}`}>⚔ {t.community.newChallenge}</Link>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

function PointsHistory({ c }: { c: Community }) {
  const { s, t, tr, lang } = useApp();
  const rows = s.ledger.filter((e) => e.communityId === c.id && e.memberId === s.actingAs).sort((a, b) => b.at - a.at || Number(b.id.slice(1)) - Number(a.id.slice(1)));
  return (
    <section className="stack-sm" aria-labelledby="ph">
      <div className="row between">
        <h2 id="ph">{t.pointsPage.title}</h2>
        <span>{t.wallet.available}: <b><Yap n={balance(s, s.actingAs)} /></b></span>
      </div>
      <p className="small muted">{t.pointsPage.hint} <Link to="/wallet">{t.pointsPage.openWallet} →</Link></p>
      {rows.length === 0 ? (
        <Empty>{t.pointsPage.empty}</Empty>
      ) : (
        <div className="table-wrap">
          <table className="board">
            <thead>
              <tr>
                <th scope="col">{t.pointsPage.when}</th>
                <th scope="col">{t.pointsPage.what}</th>
                <th scope="col" className="r">{t.pointsPage.amount}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((e) => {
                const ref = e.ref.type === 'market' ? s.markets[e.ref.id] : e.ref.type === 'challenge' ? s.challenges[e.ref.id] : null;
                const title = ref ? ('question' in ref ? ref.question : ref.claim) : null;
                const href = e.ref.type === 'market' ? `/c/${c.id}/m/${e.ref.id}` : e.ref.type === 'challenge' ? `/c/${c.id}/ch/${e.ref.id}` : null;
                return (
                  <tr key={e.id}>
                    <td className="num small">{fmtDate(e.at, lang)}</td>
                    <td>
                      <div>{t.wallet.kinds[e.kind]}</div>
                      {title && href && <Link to={href} className="small">{tr(title)}</Link>}
                    </td>
                    <td className="r num" style={{ color: e.delta > 0 ? 'var(--yes)' : 'var(--no)' }}>{fmtYapSigned(e.delta, lang)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Settings({ c }: { c: Community }) {
  const { s, t, run, toast, pending } = useApp();
  const admin = c.admins.includes(s.actingAs);
  const [cap, setCap] = useState(c.settings.stakeCap);
  const [win, setWin] = useState(String(c.settings.disputeWindowHours));
  const [rp, setRp] = useState(c.settings.allowResolverPositions);
  const [vis, setVis] = useState<Visibility>(c.settings.defaultVisibility);
  const [ch, setCh] = useState(c.settings.allowChallenges);
  return (
    <section className="stack" aria-labelledby="st">
      <h2 id="st">{t.settings.title}</h2>
      {!admin && <p className="note">{t.settings.adminOnly}</p>}
      <form
        className="card stack"
        onSubmit={(e) => {
          e.preventDefault();
          void run({ type: 'UPDATE_SETTINGS', communityId: c.id, patch: { stakeCap: cap, disputeWindowHours: Number(win), allowResolverPositions: rp, defaultVisibility: vis, allowChallenges: ch } }, t.settings.saved);
        }}
      >
        <fieldset disabled={!admin} className="stack">
          <div className="field">
            <label htmlFor="cap">{t.settings.cap}</label>
            <YapInput id="cap" value={cap} onChange={setCap} describedBy="cap-h" />
            <span id="cap-h" className="hint">{t.settings.capHint}</span>
          </div>
          <div className="field">
            <label htmlFor="win">{t.settings.window}</label>
            <input id="win" type="number" inputMode="numeric" min={24} max={72} value={win} onChange={(e) => setWin(e.target.value)} aria-describedby="win-h" />
            <span id="win-h" className="hint">{t.settings.windowHint}</span>
          </div>
          <label className="check">
            <input type="checkbox" checked={rp} onChange={(e) => setRp(e.target.checked)} />
            <span>{t.settings.resolverPositions}</span>
          </label>
          <label className="check">
            <input type="checkbox" checked={ch} onChange={(e) => setCh(e.target.checked)} />
            <span>{t.settings.challenges}</span>
          </label>
          <div className="field">
            <span className="label" id="dv">{t.settings.defaultVisibility}</span>
            <Seg<Visibility> label={t.settings.defaultVisibility} value={vis} onChange={setVis}
              options={[{ value: 'open', label: t.visibility.open }, { value: 'hidden', label: t.visibility.hidden[s.proto.hiddenTerm] }]} />
          </div>
          {admin && <button type="submit" className="btn" disabled={pending}>{pending ? t.common.saving : t.common.save}</button>}
        </fieldset>
      </form>
      <div className="card stack-sm">
        <h3>{t.settings.invite}</h3>
        <div className="row">
          <code className="mono">https://yapbet.example/#/join/{c.inviteCode}</code>
          <button type="button" className="btn ghost small" onClick={() => toast('info', t.community.copied)}>{t.community.copy}</button>
        </div>
      </div>
      <div className="card stack-sm">
        <h3>{t.settings.dataTitle}</h3>
        <p className="small muted">{t.settings.exportHint}</p>
        <div className="row">
          <button type="button" className="btn ghost small" onClick={() => toast('info', t.settings.export)}>{t.settings.export}</button>
          <button type="button" className="btn danger small" onClick={() => toast('info', t.settings.leaveMock)}>{t.settings.leave}</button>
        </div>
      </div>
    </section>
  );
}

function Stats({ cid }: { cid: string }) {
  const { s, t, lang } = useApp();
  const st = communityStats(s, cid);
  const num = (n: number): string => new Intl.NumberFormat(lang === 'ru' ? 'ru-RU' : 'en-GB').format(n);
  return (
    <dl className="cstats" aria-label={t.community.stats.season}>
      <div><dt>{t.community.stats.season}</dt><dd className="sr-only">—</dd></div>
      <div><dd className="num">{num(st.settledMarkets)}</dd><dt>{t.community.stats.settled}</dt></div>
      <div><dd className="num">{num(st.predictions)}</dd><dt>{t.community.stats.predictions}</dt></div>
      <div><dd className="num">{fmtYap(st.openPool, lang)} YAP</dd><dt>{t.community.stats.openPool}</dt></div>
    </dl>
  );
}
