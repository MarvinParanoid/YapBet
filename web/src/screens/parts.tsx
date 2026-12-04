import type { Schemas } from '../api/client';
import { useI18n } from '../i18n';
import { fmtDate, fmtRel, ts } from '../lib/format';
import { fmtMultiplier, ratioToPercent, yip } from '../lib/money';
import { serverNow } from '../lib/serverTime';
import { Pill, SplitBar, Who, Yap } from '../ui/components';
import { Link } from '../ui/router';

type Market = Schemas['Market'];
type Challenge = Schemas['Challenge'];

export function MarketPool({ m }: { m: Market }) {
  const { t, lang } = useI18n();
  const loc = lang === 'ru' ? 'ru-RU' : 'en-GB';
  if (m.visibility === 'NAMES_HIDDEN') {
    const a = m.aggregates;
    if (!a.shown) return <p className="small muted">{t.market.hiddenPending}</p>;
    return (
      <div className="stack-sm">
        <SplitBar yesPct={a.yes_share_pct} forecast={a.community_probability_pct} label={`${t.market.yesSide} ≈${a.yes_share_pct}%`} />
        <div className="split-legend">
          <span><b className="num">≈{a.yes_share_pct}%</b> {t.market.yesSide} · <b className="num">≈{a.no_share_pct}%</b> {t.market.noSide}</span>
          {a.community_probability_pct !== null && <span>{t.market.community} <b className="num">≈{a.community_probability_pct}%</b></span>}
        </div>
        <p className="small muted">{t.market.namesHiddenNote}</p>
      </div>
    );
  }
  const p = m.pool;
  const total = yip(p.total);
  const yesPct = total > 0n ? Number((yip(p.yes_total) * 100n) / total) : null;
  return (
    <div className="stack-sm">
      <SplitBar yesPct={yesPct} forecast={p.community_probability ? ratioToPercent(p.community_probability) : null} label={`${t.market.pool}`} />
      <div className="split-legend">
        <span>
          {t.market.yesSide} <Yap v={p.yes_total} coin={false} /> {p.yes_multiplier ? <span className="muted">({fmtMultiplier(p.yes_multiplier, loc)})</span> : null}
        </span>
        <span>
          {t.market.noSide} <Yap v={p.no_total} coin={false} /> {p.no_multiplier ? <span className="muted">({fmtMultiplier(p.no_multiplier, loc)})</span> : null}
        </span>
      </div>
      {p.community_probability && <p className="small muted">{t.market.community} <b className="num">{ratioToPercent(p.community_probability)}%</b></p>}
    </div>
  );
}

/** PF-07: the resolver is named on every market card and header, in both visibilities. */
export function ResolverLine({ m }: { m: Market }) {
  const { t } = useI18n();
  return (
    <p className="small muted row" style={{ gap: 6 }}>
      <span>{t.market.resolvedBy}:</span> <Who m={m.resolver} />
      {m.reviewer && (
        <>
          <span>· {t.market.reviewedBy}:</span> <Who m={m.reviewer} />
        </>
      )}
    </p>
  );
}

export function MarketRow({ m }: { m: Market }) {
  const { t, lang } = useI18n();
  const closeAt = ts(m.rules.close_at);
  return (
    <Link to={`/c/${m.community_id}/m/${m.market_id}`} className="item" style={{ alignItems: 'flex-start' }}>
      <div className="grow stack-sm">
        <div className="title">{m.question}</div>
        <ResolverLine m={m} />
        <div className="row">
          <Pill tone={m.status === 'OPEN' ? 'acid' : m.status === 'DISPUTED' || m.status === 'PROPOSED' ? 'warn' : ''}>{t.market.status[m.status] ?? m.status}</Pill>
          {m.status === 'OPEN' && <span className="small muted">{t.market.closes} {fmtRel(closeAt, serverNow(), lang)}</span>}
          {m.my_position && <span className="small"><Yap v={m.my_position.total_stake} /> {m.my_position.side === 'YES' ? t.market.yesSide : t.market.noSide}</span>}
        </div>
      </div>
    </Link>
  );
}

/** PF-06: challenges carry the same visual weight as markets. */
export function ChallengeRow({ c }: { c: Challenge }) {
  const { t, lang } = useI18n();
  const side = (s: 'YES' | 'NO'): string => (s === 'YES' ? t.market.yesSide : t.market.noSide);
  return (
    <Link to={`/c/${c.community_id}/ch/${c.challenge_id}`} className="item" style={{ alignItems: 'flex-start' }}>
      <div className="grow stack-sm">
        <div className="title">{c.claim}</div>
        <p className="small muted row" style={{ gap: 6 }}>
          <Who m={c.proposer} /> {t.challenge.theySay(side(c.proposer_side))} → <Who m={c.opponent} />
        </p>
        <div className="row">
          <Pill tone={c.status === 'OPEN' ? 'acid' : c.status === 'DISPUTED' ? 'warn' : ''}>{t.challenge.status[c.status] ?? c.status}</Pill>
          <span className="small"><Yap v={c.proposer_stake} /></span>
          {c.status === 'OPEN' && <span className="small muted">{t.challenge.acceptBy} {fmtDate(ts(c.accept_deadline), lang)}</span>}
        </div>
      </div>
    </Link>
  );
}

export function SideLabel({ side }: { side: 'YES' | 'NO' }) {
  const { t } = useI18n();
  return <>{side === 'YES' ? t.market.yesSide : t.market.noSide}</>;
}
