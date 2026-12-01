import { indicativeMultiplier, pools } from '../domain/pool';
import { marketStatus, positionOf } from '../state/logic';
import { communityProbability, hiddenAggregates } from '../state/selectors';
import { useApp } from '../state/store';
import type { Market } from '../state/types';
import { Pts, sideLabel, SplitBar, Stamp, StatusPill, useName, VisibilityPill } from '../ui/components';
import { fmtDec, fmtRel, fmtTime } from '../ui/format';
import { Link } from '../ui/router';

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
    const label = `${t.common.yes} ${agg.yesSharePct ?? 0}% ${t.market.poolOf}; ${t.market.groupForecast} ${agg.communityProbability ?? '—'}%`;
    return (
      <div className="stack-sm">
        <SplitBar yesShare={share} forecast={agg.communityProbability} label={label} />
        <div className="split-legend">
          <span>
            <b className="num" style={{ color: 'var(--yes)' }}>≈{agg.yesSharePct}%</b> {t.common.yes} · <b className="num" style={{ color: 'var(--no)' }}>≈{100 - (agg.yesSharePct ?? 0)}%</b> {t.common.no} <span className="muted">{t.market.poolOf}</span>
          </span>
          {agg.communityProbability !== null && (
            <span>
              ▾ {t.market.groupForecast} <b className="num">≈{agg.communityProbability}%</b>
            </span>
          )}
        </div>
        {!compact && (
          <p className="small muted">
            {t.market.count}: <span className="num">{agg.countLabel}</span> · {t.market.batched(fmtTime(agg.asOf, lang))}
          </p>
        )}
      </div>
    );
  }

  const stakes = m.predictions.map((p) => ({ seq: p.seq, member: p.memberId, side: p.side, amount: p.stake }));
  const pl = pools(stakes);
  const share = pl.total ? pl.yes / pl.total : null;
  const fc = communityProbability(m);
  const nF = m.predictions.filter((p) => p.probability !== null).length;
  const yesPct = share === null ? null : Math.round(share * 100);
  const mY = indicativeMultiplier(stakes, 'yes');
  const mN = indicativeMultiplier(stakes, 'no');
  const label = share === null ? t.market.emptyPool : `${t.common.yes} ${yesPct}% ${t.market.poolOf}; ${t.market.groupForecast} ${fc ?? '—'}%`;
  const showShare = mode !== 'multiplier';
  const showMult = mode !== 'share';

  return (
    <div className="stack-sm">
      <SplitBar yesShare={share} forecast={fc} label={label} />
      {share === null ? (
        <p className="small muted">{t.market.emptyPool}</p>
      ) : (
        <div className="split-legend">
          <span>
            <b className="num" style={{ color: 'var(--yes)' }}>{showShare ? `${yesPct}%` : mY ? `×${fmtDec(mY, 2, lang)}` : '—'}</b> {t.common.yes}
            {' · '}
            <b className="num" style={{ color: 'var(--no)' }}>{showShare ? `${100 - (yesPct ?? 0)}%` : mN ? `×${fmtDec(mN, 2, lang)}` : '—'}</b> {t.common.no}
            {showShare && <span className="muted"> {t.market.poolOf}</span>}
            {showShare && showMult && !compact && (
              <span className="muted num"> (×{mY ? fmtDec(mY, 2, lang) : '—'} / ×{mN ? fmtDec(mN, 2, lang) : '—'})</span>
            )}
          </span>
          <span>
            ▾ {t.market.groupForecast} <b className="num">{fc === null ? '—' : `${fc}%`}</b>
            {!compact && fc !== null && <span className="muted"> · {t.market.groupForecastHint(nF)}</span>}
          </span>
        </div>
      )}
      {!compact && share !== null && <p className="small muted">{t.market.notChance}</p>}
      {!compact && share !== null && (pl.yes === 0 || pl.no === 0) && status === 'open' && <p className="note small">{t.market.oneSided}</p>}
      {compact && <span className="small muted num">{t.points(pl.total)}</span>}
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

export function MarketRow({ m }: { m: Market }) {
  const { s, t, tr, lang } = useApp();
  const name = useName();
  const status = marketStatus(s, m);
  const pos = positionOf(m, s.actingAs);
  return (
    <li className="mrow">
      <div>
        <Link className="question" to={`/c/${m.communityId}/m/${m.id}`}>
          {tr(m.question)}
        </Link>
        <div className="meta">
          <StatusPill status={status} />
          {m.visibility === 'hidden' && <VisibilityPill v="hidden" />}
          {status === 'open' && (
            <span>
              {t.time.closes} {fmtRel(m.closeAt, s.now, lang)}
            </span>
          )}
          <span>{t.feed.resolver(name(m.resolverId))}</span>
          {pos && (
            <span className={`pill ${pos.side}`}>{t.feed.yourPosition(sideLabel(t, pos.side), t.points(pos.stake))}</span>
          )}
        </div>
      </div>
      <div className="figure">{m.settlement ? <SettlementStamp m={m} /> : <PoolSummary m={m} compact />}</div>
    </li>
  );
}

export function Balance({ cid }: { cid: string }) {
  const { s } = useApp();
  const b = s.ledger.filter((e) => e.communityId === cid && e.memberId === s.actingAs).reduce((a, e) => a + e.delta, 0);
  return <Pts n={b} />;
}
