/**
 * YAP wallet (prototype). The only screens that use YapChain words (frontend-integration §4.3, CP-1/CP-2).
 * Everything here is SIMULATED: no node, no explorer, no keys. Deposits arrive only through the prototype button;
 * withdrawals get mock transaction ids and become "confirmed" when the prototype clock moves.
 */
import { useState } from 'react';
import { balance, locked } from '../state/logic';
import { MIN_DEPOSIT, NETWORK_FEE, parseYap, yap } from '../state/money';
import { useApp } from '../state/store';
import type { LedgerEntry } from '../state/types';
import { Empty, Yap, YapCoin } from '../ui/components';
import { fmtDate, fmtYap, fmtYapSigned } from '../ui/format';
import { go, Link } from '../ui/router';

const short = (id: string): string => `${id.slice(0, 8)}…${id.slice(-6)}`;

function Copy({ value, label }: { value: string; label: string }) {
  const { t, toast } = useApp();
  return (
    <button
      type="button"
      className="btn ghost small"
      aria-label={`${t.community.copy}: ${label}`}
      onClick={() => {
        void navigator.clipboard?.writeText(value).catch(() => undefined);
        toast('info', t.community.copied);
      }}
    >
      {t.community.copy}
    </button>
  );
}

function SimBanner() {
  const { t } = useApp();
  return (
    <p className="note sim" role="note">
      <b>{t.wallet.simTitle}</b> {t.wallet.simBody}
    </p>
  );
}

export function YapInput({ id, value, onChange, describedBy, max }: { id: string; value: number; onChange: (yip: number) => void; describedBy?: string; max?: number }) {
  const { lang } = useApp();
  const [text, setText] = useState(fmtYap(value, lang).replace(/\s/g, ''));
  const [shown, setShown] = useState(value);
  if (shown !== value) {
    // external change (chip, Max): resync the text
    setShown(value);
    setText(fmtYap(value, lang).replace(/\s/g, ''));
  }
  return (
    <span className="yap-input">
      <input
        id={id}
        className="amount-input"
        type="text"
        inputMode="decimal"
        autoComplete="off"
        value={text}
        aria-describedby={describedBy}
        onChange={(e) => {
          setText(e.target.value);
          const v = parseYap(e.target.value);
          const next = v === null ? 0 : max !== undefined ? Math.min(v, max) : v;
          setShown(next);
          onChange(next);
        }}
      />
      <span className="unit" aria-hidden="true">YAP</span>
    </span>
  );
}

function History() {
  const { s, t, tr, lang } = useApp();
  const rows = s.ledger.filter((e) => e.memberId === s.actingAs).slice().reverse();
  if (rows.length === 0) return <Empty>{t.wallet.historyEmpty}</Empty>;
  const where = (e: LedgerEntry): string => {
    if (!e.communityId) return '';
    const c = s.communities[e.communityId];
    return c ? tr(c.name) : '';
  };
  return (
    <ul className="tx-list" aria-label={t.wallet.history}>
      {rows.slice(0, 14).map((e) => (
        <li key={e.id} className="tx-row">
          <span className={`tx-ico ${e.delta > 0 ? 'in' : 'out'}`} aria-hidden="true">{e.chain ? (e.delta > 0 ? '↓' : '↑') : e.delta > 0 ? '+' : '−'}</span>
          <span className="tx-main">
            <span className="tx-label">{t.wallet.kinds[e.kind]}</span>
            <span className="small muted">
              {fmtDate(e.at, lang)}
              {where(e) ? ` · ${where(e)}` : ''}
            </span>
            {e.chain && (
              <span className="tx-chain small">
                <span className={`pill ${e.chain.status === 'final' ? 'ok' : 'wait'}`}>{e.chain.status === 'final' ? t.wallet.final : t.wallet.sent}</span>
                <span className="pill sim">{t.wallet.simulated}</span>
                <code title={e.chain.yapTxId}>tx {short(e.chain.yapTxId)}</code>
                {e.chain.height !== null && <span className="muted">{t.wallet.block(e.chain.height)}</span>}
              </span>
            )}
          </span>
          <span className={`tx-amt num ${e.delta > 0 ? 'pos' : ''}`}>{fmtYapSigned(e.delta, lang)}</span>
        </li>
      ))}
    </ul>
  );
}

function Overview() {
  const { s, t } = useApp();
  const avail = balance(s, s.actingAs);
  const lock = locked(s, s.actingAs);
  const grant = s.ledger.find((e) => e.memberId === s.actingAs && e.kind === 'welcome_grant');
  return (
    <>
      <section className="card wallet-hero stack" aria-labelledby="w-h">
        <span className="kicker" id="w-h">{t.wallet.available}</span>
        <div className="wallet-balance">
          <YapCoin size={44} />
          <span className="num">{<Yap n={avail} coin={false} />}</span>
        </div>
        <div className="figures three">
          <div className="figure-tile"><span className="k">{t.wallet.locked}</span><span className="v num"><Yap n={lock} coin={false} /></span><span className="d">{t.wallet.lockedD}</span></div>
          <div className="figure-tile"><span className="k">{t.wallet.held}</span><span className="v num"><Yap n={avail + lock} coin={false} /></span><span className="d">{t.wallet.heldD}</span></div>
          <div className="figure-tile"><span className="k">{t.wallet.grant}</span><span className="v num">{grant ? <Yap n={grant.delta} coin={false} /> : '—'}</span><span className="d">{t.wallet.grantD}</span></div>
        </div>
        <div className="row">
          <Link className="btn" to="/wallet/add">↓ {t.wallet.add}</Link>
          <Link className="btn ghost" to="/wallet/withdraw">↑ {t.wallet.withdraw}</Link>
        </div>
        <p className="small muted">{t.wallet.custody}</p>
      </section>
      <section className="stack-sm" aria-labelledby="h-h">
        <div className="row between">
          <h2 id="h-h">{t.wallet.history}</h2>
          <span className="small muted">{t.wallet.historyHint}</span>
        </div>
        <History />
      </section>
    </>
  );
}

function AddYap() {
  const { s, t, run } = useApp();
  const [amt, setAmt] = useState(yap(25));
  const cli = `yap network transfer --from KEY --to ${s.wallet.reserveAddress} --amount ${fmtYap(amt, 'en').replace(/,/g, '')}YAP --memo ${s.wallet.depositCode} --wait`;
  return (
    <section className="card stack" aria-labelledby="add-h">
      <h2 id="add-h">{t.wallet.addTitle}</h2>
      <p className="small">{t.wallet.custody}</p>
      <dl className="kv">
        <dt>{t.wallet.network}</dt>
        <dd>{t.wallet.networkName} · <code>yapchain-testnet-2</code></dd>
        <dt>{t.wallet.reserve}</dt>
        <dd className="addr-row"><code className="addr">{s.wallet.reserveAddress}</code><Copy value={s.wallet.reserveAddress} label={t.wallet.reserve} /></dd>
        <dt>{t.wallet.code}</dt>
        <dd className="addr-row"><code className="addr code">{s.wallet.depositCode}</code><Copy value={s.wallet.depositCode} label={t.wallet.code} /></dd>
      </dl>
      <p className="note warn small">{t.wallet.codeWarn}</p>
      <p className="small muted">{t.wallet.addRules(fmtYapPlain(MIN_DEPOSIT), fmtYapPlain(NETWORK_FEE))}</p>
      <div className="field">
        <span className="label">{t.wallet.cli}</span>
        <pre className="cli"><code>{cli}</code></pre>
      </div>
      <p className="small muted">{t.wallet.afterSend} {t.wallet.neverKey}</p>
      <div className="proto-box stack-sm">
        <span className="kicker">{t.wallet.protoOnly}</span>
        <div className="row">
          <YapInput id="dep-amt" value={amt} onChange={setAmt} />
          <button type="button" className="btn ghost" onClick={() => void run({ type: 'DEPOSIT', amount: amt }, t.wallet.arrived).then((e) => { if (!e) go('/wallet'); })}>
            {t.wallet.simulateDeposit}
          </button>
        </div>
      </div>
    </section>
  );
}

const fmtYapPlain = (yip: number): string => fmtYap(yip, 'en');

function Withdraw() {
  const { s, t, run, pending } = useApp();
  const avail = balance(s, s.actingAs);
  const [amt, setAmt] = useState(Math.min(yap(50), avail));
  const net = Math.max(0, amt - NETWORK_FEE);
  return (
    <section className="card stack" aria-labelledby="wd-h">
      <h2 id="wd-h">{t.wallet.withdrawTitle}</h2>
      <p className="small">{t.wallet.custody}</p>
      <div className="field">
        <span className="label">{t.wallet.to}</span>
        <span className="addr-row"><code className="addr">{s.wallet.withdrawalAddress}</code><span className="pill ok">{s.wallet.addressVerified ? t.wallet.verified : t.wallet.unverified}</span></span>
        <span className="hint">{t.wallet.addressD}</span>
      </div>
      <div className="field">
        <label htmlFor="wd-amt">{t.wallet.amount}</label>
        <div className="row">
          <YapInput id="wd-amt" value={amt} onChange={setAmt} max={avail} describedBy="wd-h2" />
          <button type="button" className="chip" onClick={() => setAmt(avail)}>{t.wallet.max}</button>
        </div>
        <span id="wd-h2" className="hint">{t.wallet.limit}</span>
      </div>
      <div className="figures three">
        <div className="figure-tile"><span className="k">{t.wallet.amount}</span><span className="v num"><Yap n={amt} coin={false} /></span><span className="d">{t.wallet.fromBalance}</span></div>
        <div className="figure-tile"><span className="k">{t.wallet.fee}</span><span className="v num"><Yap n={NETWORK_FEE} coin={false} /></span><span className="d">{t.wallet.feeD}</span></div>
        <div className="figure-tile"><span className="k">{t.wallet.receive}</span><span className="v num"><Yap n={net} coin={false} /></span><span className="d">{t.wallet.receiveD}</span></div>
      </div>
      <p className="note small">{t.wallet.backup}</p>
      <button type="button" className="btn" disabled={pending || amt <= NETWORK_FEE} onClick={() => void run({ type: 'WITHDRAW', amount: amt }, t.wallet.requested).then((e) => { if (!e) go('/wallet'); })}>
        {t.wallet.confirmWithdraw(t.yap(amt))}
      </button>
    </section>
  );
}

export function Wallet({ view }: { view: 'overview' | 'add' | 'withdraw' }) {
  const { t } = useApp();
  return (
    <div className="content single">
      <main id="main" tabIndex={-1} className="stack">
        {view !== 'overview' && <Link to="/wallet" className="small">← {t.wallet.title}</Link>}
        <header className="stack-sm">
          <h1>{t.wallet.title}</h1>
        </header>
        <SimBanner />
        {view === 'overview' && <Overview />}
        {view === 'add' && <AddYap />}
        {view === 'withdraw' && <Withdraw />}
      </main>
    </div>
  );
}
