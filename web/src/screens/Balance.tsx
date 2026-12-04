import { useBalance, useHistory } from '../api/hooks';
import { features } from '../features';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { Empty, ErrorNote, Skeleton, Yap } from '../ui/components';
import { Pending } from '../ui/Pending';
import { Link } from '../ui/router';
import { useErrorText } from '../ui/useErrorText';

/** Balance and history. Ordinary rows never show chain fields (no yap_tx_id) and never branch on a mode (SC-7). */
export function Balance() {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const bal = useBalance();
  const hist = useHistory();
  return (
    <div className="stack">
      <h1>{t.balance.title}</h1>
      {bal.isPending ? <Skeleton lines={2} /> : bal.error ? <ErrorNote text={err(bal.error)} onRetry={() => void bal.refetch()} /> : (
        <section className="card stack-sm" aria-label={t.balance.title}>
          <span className="kicker">{t.balance.available}</span>
          <span className="big-amt" data-testid="available"><Yap v={bal.data.balance.available} /></span>
          <dl className="facts"><dt>{t.balance.locked}</dt><dd><Yap v={bal.data.balance.locked} /></dd></dl>
        </section>
      )}
      <section className="stack-sm" aria-label={t.balance.historyTitle}>
        <h2>{t.balance.historyTitle}</h2>
        {hist.isPending ? <Skeleton /> : hist.error ? <ErrorNote text={err(hist.error)} onRetry={() => void hist.refetch()} /> : hist.items.length === 0 ? <Empty>{t.balance.none}</Empty> : (
          <ul className="list">
            {hist.items.map((h) => {
              const to = h.ref.type === 'MARKET' && h.community_id ? `/c/${h.community_id}/m/${h.ref.id}` : h.ref.type === 'CHALLENGE' && h.community_id ? `/c/${h.community_id}/ch/${h.ref.id}` : null;
              const body = (
                <>
                  <span className="grow"><span className="title">{t.balance.reasons[h.reason] ?? h.reason}</span><br /><span className="small muted">{fmtDate(ts(h.posted_at), lang)}</span></span>
                  <span style={{ textAlign: 'right' }}><Yap v={h.delta} signed coin={false} /><br /><span className="small muted">{t.balance.after} <Yap v={h.available_after} coin={false} /></span></span>
                </>
              );
              return <li key={h.entry_id}>{to ? <Link to={to} className="item">{body}</Link> : <div className="item">{body}</div>}</li>;
            })}
          </ul>
        )}
        {hist.hasNextPage && <button className="btn small" onClick={() => void hist.fetchNextPage()}>{t.common.more}</button>}
      </section>
      {features.receipts ? null : <Pending feature="receipts" text={t.balance.receiptsSoon} />}
      <p className="small"><Link to="/rules">{t.balance.about}</Link></p>
    </div>
  );
}
