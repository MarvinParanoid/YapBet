import { useState } from 'react';
import { useActivity, useChallenges, useCommunity, useCreateInvitation, useMarkets, useMembers, type ChallengeView, type MarketView } from '../api/hooks';
import { features } from '../features';
import { useI18n } from '../i18n';
import { fmtRel, ts } from '../lib/format';
import { serverNow } from '../lib/serverTime';
import { CommunityBadge, Empty, ErrorNote, Pill, Seg, Skeleton, Who, hueOf } from '../ui/components';
import { Pending } from '../ui/Pending';
import { Link, type CommunityTab } from '../ui/router';
import { useErrorText } from '../ui/useErrorText';
import { NotFound } from './System';
import { ChallengeRow, MarketRow } from './parts';
import { DangerZone, MemberAdmin } from './CommunityAdmin';

export function Community({ cid, tab }: { cid: string; tab: CommunityTab }) {
  const { t } = useI18n();
  const err = useErrorText();
  const c = useCommunity(cid);
  if (c.isPending) return <Skeleton lines={4} />;
  if (c.error) return (c.error as { status?: number }).status === 404 ? <NotFound /> : <ErrorNote text={err(c.error)} onRetry={() => void c.refetch()} />;
  const com = c.data;
  const closed = com.status === 'CLOSED';
  const tabs: { id: CommunityTab; label: string }[] = [
    { id: 'markets', label: t.community.markets },
    { id: 'challenges', label: t.community.challenges },
    { id: 'activity', label: t.community.activity },
    { id: 'members', label: t.community.members },
    { id: 'board', label: t.community.boards },
    { id: 'settings', label: t.community.settings },
  ];
  return (
    <div className="stack">
      <div className="row">
        <CommunityBadge name={com.name} hue={hueOf(com.community_id)} size="lg" />
        <div className="grow" style={{ flex: 1, minWidth: 0 }}>
          <h1 style={{ overflowWrap: 'anywhere' }}>{com.name}</h1>
          <p className="small muted">{t.common.members(com.active_member_count)}</p>
        </div>
      </div>
      {closed ? (
        <div className="note warn">{t.community.closed}</div>
      ) : (
        <div className="grid2">
          <Link to={`/c/${cid}/new?kind=market`} className="btn primary">{t.community.newMarket}</Link>
          <Link to={`/c/${cid}/new?kind=challenge`} className="btn" data-testid="dare-cta">{t.community.dare}</Link>
        </div>
      )}
      <nav className="tabs" aria-label={com.name}>
        {tabs.map((x) => <Link key={x.id} to={x.id === 'markets' ? `/c/${cid}` : `/c/${cid}/${x.id}`} aria-current={x.id === tab ? 'page' : undefined}>{x.label}</Link>)}
      </nav>
      {tab === 'markets' && <Markets cid={cid} />}
      {tab === 'challenges' && <Challenges cid={cid} />}
      {tab === 'activity' && <Activity cid={cid} />}
      {tab === 'members' && <Members cid={cid} />}
      {tab === 'board' && (features.leaderboard ? null : <Pending feature="leaderboard" text={t.placeholder.boards} />)}
      {tab === 'settings' && <Settings cid={cid} />}
    </div>
  );
}

function Markets({ cid }: { cid: string }) {
  const { t } = useI18n();
  const err = useErrorText();
  const [view, setView] = useState<MarketView>('OPEN');
  const q = useMarkets(cid, view);
  return (
    <div className="stack-sm">
      <Seg<MarketView> label={t.community.markets} value={view} onChange={setView} options={[
        { value: 'OPEN', label: t.community.viewOpen }, { value: 'CLOSING_SOON', label: t.community.viewClosing }, { value: 'BEING_RESOLVED', label: t.community.viewResolving }, { value: 'RESOLVED', label: t.community.viewResolved }, { value: 'MINE', label: t.community.viewMine }, { value: 'PENDING_CONSENT', label: t.community.viewConsent },
      ]} />
      {q.isPending ? <Skeleton /> : q.error ? <ErrorNote text={err(q.error)} onRetry={() => void q.refetch()} /> : q.items.length === 0 ? <Empty>{t.community.noMarkets}</Empty> : (
        <ul className="list">{q.items.map((m) => <li key={m.market_id}><MarketRow m={m} /></li>)}</ul>
      )}
      {q.hasNextPage && <button className="btn small" onClick={() => void q.fetchNextPage()}>{t.common.more}</button>}
    </div>
  );
}

function Challenges({ cid }: { cid: string }) {
  const { t } = useI18n();
  const err = useErrorText();
  const [view, setView] = useState<ChallengeView>('ACTIVE');
  const q = useChallenges(cid, view);
  return (
    <div className="stack-sm">
      <div className="card accent row between">
        <span>{t.community.dareLead}</span>
        <Link to={`/c/${cid}/new?kind=challenge`} className="btn primary small">{t.community.dare}</Link>
      </div>
      <Seg<ChallengeView> label={t.community.challenges} value={view} onChange={setView} options={[{ value: 'ACTIVE', label: t.community.chActive }, { value: 'ENDED', label: t.community.chEnded }, { value: 'MINE', label: t.community.chMine }]} />
      {q.isPending ? <Skeleton /> : q.error ? <ErrorNote text={err(q.error)} onRetry={() => void q.refetch()} /> : q.items.length === 0 ? <Empty>{t.community.noChallenges}</Empty> : (
        <ul className="list">{q.items.map((c) => <li key={c.challenge_id}><ChallengeRow c={c} /></li>)}</ul>
      )}
      {q.hasNextPage && <button className="btn small" onClick={() => void q.fetchNextPage()}>{t.common.more}</button>}
    </div>
  );
}

function Activity({ cid }: { cid: string }) {
  const { t, lang } = useI18n();
  const q = useActivity(cid);
  if (q.isPending) return <Skeleton />;
  if (q.items.length === 0) return <Empty>{t.common.none}</Empty>;
  return (
    <ul className="list">
      {q.items.map((a) => {
        const path = a.ref.type === 'MARKET' ? `/c/${cid}/m/${a.ref.id}` : a.ref.type === 'CHALLENGE' ? `/c/${cid}/ch/${a.ref.id}` : null;
        const body = (
          <span className="grow">
            <span className="title">{t.community.activityKinds[a.kind] ?? a.kind}</span>
            {a.title ? <><br /><span className="small">{a.title}</span></> : null}
            <br /><span className="small muted">{'actor' in a && a.actor ? <Who m={a.actor} /> : null} {fmtRel(ts(a.at), serverNow(), lang)}</span>
          </span>
        );
        return <li key={a.activity_id}>{path ? <Link to={path} className="item">{body}</Link> : <div className="item">{body}</div>}</li>;
      })}
    </ul>
  );
}

function Members({ cid }: { cid: string }) {
  const { t } = useI18n();
  const q = useMembers(cid);
  if (q.isPending) return <Skeleton />;
  return (
    <ul className="list">
      {(q.data ?? []).map((m) => (
        <li key={m.member.member_id} className="item" style={{ flexWrap: 'wrap' }}>
          <Who m={m.member} />
          <span className="spacer" style={{ flex: 1 }} />
          <Pill>{m.role}</Pill>
          {!m.member.is_me && <Link to={`/c/${cid}/new?kind=challenge&opponent=${m.member.member_id}`} className="btn small">{t.community.dare}</Link>}
          <MemberAdmin cid={cid} m={m} />
        </li>
      ))}
    </ul>
  );
}

function Settings({ cid }: { cid: string }) {
  const { t } = useI18n();
  const err = useErrorText();
  const c = useCommunity(cid);
  const inv = useCreateInvitation(cid);
  const [copied, setCopied] = useState(false);
  const link = inv.data ? `${window.location.origin}/i/${inv.data.code}` : null;
  const isAdmin = c.data?.my_membership.role === 'OWNER' || c.data?.my_membership.role === 'ADMIN';
  return (
    <div className="stack">
      <section className="card stack-sm">
        <h2>{t.community.houseRules}</h2>
        {c.data && c.data.house_rules.length > 0 ? <ol>{c.data.house_rules.map((r, i) => <li key={i}>{r}</li>)}</ol> : <p className="muted">{t.common.none}</p>}
      </section>
      {isAdmin || c.data?.policy.members_may_invite ? (
        <section className="card stack-sm">
          <h2>{t.community.invite}</h2>
          {inv.error && <ErrorNote text={err(inv.error)} />}
          {link ? (
            <div className="stack-sm">
              <input readOnly value={link} aria-label={t.community.invite} onFocus={(e) => e.currentTarget.select()} />
              <button className="btn small" onClick={() => { void navigator.clipboard?.writeText(link).then(() => setCopied(true)); }}>{copied ? t.community.inviteCopied : t.community.inviteCopy}</button>
            </div>
          ) : (
            <button className="btn" disabled={inv.isPending} onClick={() => inv.mutate({ expires_in: 'P7D', max_uses: 10 })}>{t.community.inviteCreate}</button>
          )}
        </section>
      ) : null}
      <DangerZone cid={cid} />
    </div>
  );
}
