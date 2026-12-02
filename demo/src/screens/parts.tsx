import { indicativeMultiplier, pools } from '../domain/pool';
import { balance, marketStatus, positionOf } from '../state/logic';
import { communityProbability, hiddenAggregates, recentActivity, visibleParticipants } from '../state/selectors';
import { useApp } from '../state/store';
import type { Market } from '../state/types';
import { Avatar, AvatarStack, Yap, sideLabel, SplitBar, Stamp, StatusPill, useName, VisibilityPill } from '../ui/components';
import { fmtDec, fmtRel, fmtTime } from '../ui/format';
import { Link } from '../ui/router';

function stakesOf(m: Market) {
  return m.predictions.map((p) => ({ seq: p.seq, member: p.memberId, side: p.side, amount: p.stake }));
}

/**
 * Pool display. Three different things, always labelled separately: how the points are split (pool share),
 * what a point would pay if the pool closed now (current multiplier), and the group's forecast probability.
 */
export function PoolSummary({ m, compact = false }: { m: Market; compact?: boolean }) {
  const { s, t, lang } = useApp();
  const mode = s.proto.poolDisplay;
  const status = marketStatus(s, m);

  if (m.visibility === 'hidden' && status !== 'settled' && status !== 'cancelled') {
    const agg = hiddenAggregates(s, m);
    if (!agg.shown) {
      return (
        <div className="stack-sm">
          <SplitBar yesShare={null} forecast={null} label={t.market.tooFew} />
          <p className="small muted">{t.market.tooFew}</p>
        </div>
      );
    }
    const share = agg.yesSharePct === null ? null : agg.yesSharePct / 100;
    const label = `${t.figures.share}: ${t.common.yes} ≈${agg.yesSharePct ?? 0}%; ${t.figures.forecast} ≈${agg.communityProbability ?? '—'}%`;
    return (
      <div className="stack-sm">
        <SplitBar yesShare={share} forecast={agg.communityProbability} label={label} />
        <div className="split-legend">
          <span>
            <b className="num" style={{ color: 'var(--yes)' }}>≈{agg.yesSharePct}%</b> {t.common.yes} · <b className="num" style={{ color: 'var(--no)' }}>≈{100 - (agg.yesSharePct ?? 0)}%</b> {t.common.no} <span className="muted">{t.market.poolOf}</span>
          </span>
          {agg.communityProbability !== null && <span>▾ {t.figures.forecast} <b className="num">≈{agg.communityProbability}%</b></span>}
        </div>
        {!compact && (
          <p className="small muted">
            {t.market.count}: <span className="num">{agg.countLabel}</span> · {t.market.batched(fmtTime(agg.asOf, lang))}
          </p>
        )}
      </div>
    );
  }

  const st = stakesOf(m);
  const pl = pools(st);
  const share = pl.total ? pl.yes / pl.total : null;
  const fc = communityProbability(m);
  const nF = m.predictions.filter((p) => p.probability !== null).length;
  const yesPct = share === null ? null : Math.round(share * 100);
  const mY = indicativeMultiplier(st, 'yes');
  const mN = indicativeMultiplier(st, 'no');
  const label = share === null ? t.market.emptyPool : `${t.figures.share}: ${t.common.yes} ${yesPct}%; ${t.figures.forecast} ${fc ?? '—'}%`;
  const x = (v: number | null): string => (v === null ? '—' : `×${fmtDec(v, 2, lang)}`);

  if (compact) {
    return (
      <div className="stack-sm">
        <SplitBar yesShare={share} forecast={fc} label={label} />
        {share === null ? (
          <span className="small muted">{t.market.emptyPool}</span>
        ) : (
          <>
            <span className="small">
              <b className="num" style={{ color: 'var(--yes)' }}>{yesPct}%</b> {t.common.yes} · <b className="num" style={{ color: 'var(--no)' }}>{100 - (yesPct ?? 0)}%</b> {t.common.no}{' '}
              <span className="muted">{t.market.poolOf}</span>
            </span>
            {fc !== null && <span className="small">▾ {t.figures.forecast} <b className="num">{fc}%</b></span>}
          </>
        )}
        <span className="small muted num">{t.yap(pl.total)}</span>
      </div>
    );
  }

  return (
    <div className="stack-sm">
      <SplitBar yesShare={share} forecast={fc} label={label} />
      {share === null ? (
        <p className="small muted">{t.market.emptyPool}</p>
      ) : (
        <div className="figures three" style={{ marginTop: 6 }}>
          {mode !== 'multiplier' && (
            <div className="figure-tile">
              <span className="k">{t.figures.share}</span>
              <span className="v">
                <span style={{ color: 'var(--yes)' }}>{yesPct}%</span> / <span style={{ color: 'var(--no)' }}>{100 - (yesPct ?? 0)}%</span>
              </span>
              <span className="d">{t.figures.shareD} · {t.yap(pl.total)}</span>
            </div>
          )}
          {mode !== 'share' && (
            <div className="figure-tile">
              <span className="k">{t.figures.mult}</span>
              <span className="v">
                <span style={{ color: 'var(--yes)' }}>{x(mY)}</span> / <span style={{ color: 'var(--no)' }}>{x(mN)}</span>
              </span>
              <span className="d">{t.figures.multD}</span>
            </div>
          )}
          <div className="figure-tile">
            <span className="k">▾ {t.figures.forecast}</span>
            <span className="v">{fc === null ? '—' : `${fc}%`} <span className="small muted">{t.common.yes}</span></span>
            <span className="d">{fc === null ? t.figures.forecastNone : t.figures.forecastD(nF)}</span>
          </div>
        </div>
      )}
      {share !== null && <p className="small muted">{t.market.notChance}</p>}
      {share !== null && (pl.yes === 0 || pl.no === 0) && status === 'open' && <p className="note small">{t.market.oneSided}</p>}
    </div>
  );
}

export function SettlementStamp({ m }: { m: Market }) {
  const { t } = useApp();
  const st = m.settlement;
  if (!st) return null;
  const kind = st.kind === 'EVENT_VOID' || st.kind === 'ONE_SIDED_REFUND' ? 'void' : st.outcome === 'yes' ? 'yes' : st.outcome === 'no' ? 'no' : 'void';
  const label = st.kind === 'WINNER' || st.kind === 'NO_STAKES' ? `${t.settlement.stamp[st.kind]} · ${sideLabel(t, st.outcome)}` : t.settlement.stamp[st.kind];
  return <Stamp kind={kind}>{label}</Stamp>;
}

/** Who is in a market, respecting names-hidden markets (coarse count only). */
export function Participants({ m }: { m: Market }) {
  const { s, t } = useApp();
  if (m.visibility === 'hidden') {
    const agg = hiddenAggregates(s, m);
    return <span className="who">{t.social.hiddenPeople(agg.countLabel)}</span>;
  }
  const ids = visibleParticipants(m);
  if (!ids.length) return null;
  return (
    <span className="who">
      <AvatarStack ids={ids} size="sm" max={4} />
      {t.social.people(ids.length)}
    </span>
  );
}

export function MarketRow({ m }: { m: Market }) {
  const { s, t, tr, lang } = useApp();
  const name = useName();
  const status = marketStatus(s, m);
  const pos = positionOf(m, s.actingAs);
  return (
    <li className="mcard">
      <div>
        <div className="byline">
          <Avatar id={m.creatorId} size="sm" />
          <span>{t.social.asked(name(m.creatorId))} · {fmtRel(m.createdAt, s.now, lang)}</span>
        </div>
        <Link className="question" to={`/c/${m.communityId}/m/${m.id}`}>
          {tr(m.question)}
        </Link>
        <div className="meta">
          <StatusPill status={status} />
          {m.visibility === 'hidden' && <VisibilityPill v="hidden" />}
          {status === 'open' && <span>{t.social.closes(fmtRel(m.closeAt, s.now, lang))}</span>}
          <Participants m={m} />
          {m.comments.length > 0 && <span>💬 {t.social.comments(m.comments.length)}</span>}
          {pos && <span className={`pill ${pos.side}`}>{t.feed.yourPosition(sideLabel(t, pos.side), t.yap(pos.stake))}</span>}
        </div>
      </div>
      <div className="figure">{m.settlement ? <SettlementStamp m={m} /> : <PoolSummary m={m} compact />}</div>
    </li>
  );
}

/** The member's available YAP — one balance across communities (the cid is kept for call-site symmetry). */
export function Balance({ cid }: { cid: string }) {
  const { s } = useApp();
  void cid;
  return <Yap n={balance(s, s.actingAs)} />;
}

export function ActivityFeed({ cid, limit = 7 }: { cid: string; limit?: number }) {
  const { s, t, tr, lang } = useApp();
  const name = useName();
  const items = recentActivity(s, cid, limit);
  if (!items.length) return <p className="small muted">{t.social.activityEmpty}</p>;
  return (
    <ul className="activity">
      {items.map((it, i) => {
        const m = it.ref.type === 'market' ? s.markets[it.ref.id] : undefined;
        const ch = it.ref.type === 'challenge' ? s.challenges[it.ref.id] : undefined;
        const full = m ? tr(m.question) : ch ? tr(ch.claim) : null;
        const title = full && full.length > 52 ? `${full.slice(0, 50).trimEnd()}…` : full;
        const href = m ? `/c/${cid}/m/${m.id}` : ch ? `/c/${cid}/ch/${ch.id}` : null;
        return (
          <li key={`${it.kind}-${it.ref.id}-${it.at}-${i}`}>
            {it.memberId ? <Avatar id={it.memberId} size="sm" /> : <span aria-hidden="true">⚑</span>}
            <span>
              {it.memberId && <b>{name(it.memberId)} </b>}
              {t.social.act[it.kind]}
              {it.side && <> <span className={`pill ${it.side}`}>{sideLabel(t, it.side)}</span></>}
              {title && href && <> <Link to={href}>{title}</Link></>}
              <span className="when"> · {fmtRel(it.at, s.now, lang)}</span>
            </span>
          </li>
        );
      })}
    </ul>
  );
}
