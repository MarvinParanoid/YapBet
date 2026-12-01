import { useState } from 'react';
import { indicativeMultiplier, pools, type Resolution, type Side } from '../domain/pool';
import {
  balance, canResolverPredict, disputeWindowEnd, marketStatus, positionOf, type EvidenceDraft,
} from '../state/logic';
import { useApp } from '../state/store';
import type { Evidence, Market, Receipt } from '../state/types';
import { HOUR } from '../state/util';
import { Avatar, Dialog, Empty, Pts, Seg, sideLabel, Stamp, StatusPill, useName, VisibilityPill } from '../ui/components';
import { fmtDate, fmtDec, fmtNum, fmtRel, fmtSigned, fromLocalInput, toLocalInput } from '../ui/format';
import { go, Link } from '../ui/router';
import { Participants, PoolSummary, SettlementStamp } from './parts';

export function MarketScreen({ cid, mid, receipt }: { cid: string; mid: string; receipt: string | null }) {
  const { s, t, tr, lang } = useApp();
  const m = s.markets[mid];
  const c = s.communities[cid];
  const name = useName();
  if (!m || !c) {
    return (
      <div className="content single">
        <main id="main" tabIndex={-1}>
          <Empty action={<Link className="btn" to="/">{t.common.goHome}</Link>}>{t.common.notFound}</Empty>
        </main>
      </div>
    );
  }
  const status = marketStatus(s, m);
  const rc = receipt ? s.receipts.find((r) => r.id === receipt) : undefined;

  return (
    <div className="content">
      <main id="main" tabIndex={-1} className="stack">
        <div className="stack-sm">
          <Link to={`/c/${cid}`} className="small">← {tr(c.name)}</Link>
          <div className="byline row small muted" style={{ gap: 6 }}>
            <Avatar id={m.creatorId} size="sm" />
            <span>{t.social.asked(name(m.creatorId))} · {fmtRel(m.createdAt, s.now, lang)}</span>
          </div>
          <h1 className="question big">{tr(m.question)}</h1>
          <div className="row small muted">
            <StatusPill status={status} />
            {m.visibility === 'hidden' && <VisibilityPill v={m.visibility} />}
            {m.settlement && <SettlementStamp m={m} />}
            <span>{status === 'open' ? `${t.time.closes} ${fmtDate(m.closeAt, lang)} · ${fmtRel(m.closeAt, s.now, lang)}` : `${t.time.closed} ${fmtDate(m.closeAt, lang)}`}</span>
            <Participants m={m} />
            {m.comments.length > 0 && <a href="#comments">💬 {t.social.comments(m.comments.length)}</a>}
          </div>
        </div>

        {m.visibility === 'hidden' && (
          <p className="note info small">
            <strong>{t.visibility.hidden[s.proto.hiddenTerm]}.</strong> {t.visibility.hiddenHint}
          </p>
        )}

        <details className="card rules-inline">
          <summary><b>{t.market.rules}</b> <span className="small muted">· {t.social.resolverIs(name(m.resolverId))}</span></summary>
          <div style={{ marginTop: 10 }}>
            <Rules m={m} inline />
          </div>
        </details>

        <ActionPanel m={m} />

        <section className="card" aria-labelledby="pool-h">
          <h2 id="pool-h" className="section-title">{t.market.pool}</h2>
          <PoolSummary m={m} />
        </section>

        <Predictions m={m} />
        <Comments m={m} />
        <History m={m} />
      </main>
      <aside className="rail" aria-label={t.market.rules}>
        <section className="card stack-sm rules-rail" aria-labelledby="rules-h">
          <h2 id="rules-h">{t.market.rules}</h2>
          <Rules m={m} />
        </section>
        <Receipts m={m} />
        <CancelMarket m={m} />
      </aside>
      <Dialog open={!!rc} onClose={() => go(`/c/${cid}/m/${mid}`)} title={t.receipt.title}>
        {rc && <ReceiptView r={rc} m={m} />}
      </Dialog>
    </div>
  );
}

// ------------------------------------------------------------------------------------------- rules

function Rules({ m, inline = false }: { m: Market; inline?: boolean }) {
  const { s, t, tr, lang, run, pending } = useApp();
  const name = useName();
  const [clar, setClar] = useState('');
  const resolverHasPosition = !!positionOf(m, m.resolverId);
  const canClarify = (s.actingAs === m.creatorId || s.actingAs === m.resolverId) && marketStatus(s, m) === 'open';
  const p = inline ? 'i-' : '';
  return (
    <div className="stack-sm">
      <dl className="kv">
        <dt>{t.market.criteria}</dt>
        <dd>{tr(m.criteria)}</dd>
        {tr(m.source) && (
          <>
            <dt>{t.market.source}</dt>
            <dd>{tr(m.source)}</dd>
          </>
        )}
        <dt>{t.market.resolver}</dt>
        <dd className="who"><Avatar id={m.resolverId} />{name(m.resolverId)}</dd>
        {m.reviewerId && (
          <>
            <dt>{t.market.reviewer}</dt>
            <dd>{name(m.reviewerId)}</dd>
          </>
        )}
        <dt>{t.market.ambiguity}</dt>
        <dd>{m.ambiguity === 'invalid' ? t.market.ambiguityInvalid : t.market.ambiguityResolver}</dd>
        <dt>{t.time.resolveBy}</dt>
        <dd className="num">{fmtDate(m.resolveBy, lang)}</dd>
        <dt>{t.visibility.whoSees}</dt>
        <dd>{m.visibility === 'open' ? `${t.visibility.open}. ${t.visibility.openHint}` : `${t.visibility.hidden[s.proto.hiddenTerm]}. ${t.visibility.hiddenHint}`}</dd>
      </dl>
      {resolverHasPosition && <p className="note warn small">{t.market.resolverPredicts(name(m.resolverId))}</p>}
      {m.clarifications.length > 0 && (
        <div className="stack-sm">
          <h3>{t.market.clarifications}</h3>
          <ol className="small" style={{ margin: 0, paddingLeft: 18 }}>
            {m.clarifications.map((c, i) => (
              <li key={i}>
                {c.text} <span className="muted num">({fmtDate(c.at, lang)})</span>
              </li>
            ))}
          </ol>
        </div>
      )}
      {canClarify && (
        <form className="stack-sm" onSubmit={(e) => { e.preventDefault(); void run({ type: 'CLARIFY', marketId: m.id, text: clar }).then((err) => { if (!err) setClar(''); }); }}>
          <div className="field">
            <label htmlFor={`${p}clar`}>{t.market.addClarification}</label>
            <textarea id={`${p}clar`} value={clar} onChange={(e) => setClar(e.target.value)} aria-describedby={`${p}clar-h`} />
            <span id={`${p}clar-h`} className="hint">{t.market.clarificationHint}</span>
          </div>
          <button className="btn ghost small" type="submit" disabled={pending}>{t.market.addClarification}</button>
        </form>
      )}
      <p className="small muted">🔒 {t.market.rulesFixed}</p>
    </div>
  );
}

// ------------------------------------------------------------------------------------------- actions

function ActionPanel({ m }: { m: Market }) {
  const { s, t } = useApp();
  const name = useName();
  const status = marketStatus(s, m);
  const c = s.communities[m.communityId];
  const member = c?.members.includes(s.actingAs) ?? false;
  if (status === 'open') {
    if (!member) return <p className="note warn">{t.predict.notMember}</p>;
    if (s.actingAs === m.resolverId && !canResolverPredict(s, m)) return <p className="note">{t.predict.resolverBlocked}</p>;
    return <PredictPanel m={m} />;
  }
  if (status === 'closed') {
    const fallback = s.now >= m.resolveBy + 72 * HOUR && (c?.admins.includes(s.actingAs) ?? false) && !positionOf(m, s.actingAs);
    if (s.actingAs === m.resolverId || fallback) return <ResolvePanel m={m} fallback={fallback && s.actingAs !== m.resolverId} />;
    return (
      <section className="card stack-sm">
        <p>{t.predict.closedNote} {t.resolve.waitingResolver(name(m.resolverId))}</p>
        <YourPosition m={m} />
      </section>
    );
  }
  if (status === 'proposed') return <ProposedPanel m={m} />;
  if (status === 'disputed') return <DisputePanel m={m} />;
  return <SettlementPanel m={m} />;
}

function YourPosition({ m }: { m: Market }) {
  const { s, t } = useApp();
  const p = positionOf(m, s.actingAs);
  if (!p) return null;
  return (
    <p className="row small">
      <span className="kicker">{t.market.yourPosition}</span>
      <span className={`pill ${p.side}`}>{sideLabel(t, p.side)}</span>
      <Pts n={p.stake} />
      {p.probability !== null && <span className="muted">· {t.market.yourForecast} <b className="num">{p.probability}%</b></span>}
    </p>
  );
}

function ProbabilityField({ value, onChange, required }: { value: number | null; onChange: (v: number | null) => void; required: boolean }) {
  const { t } = useApp();
  return (
    <div className="field">
      <label htmlFor="prob">
        {t.predict.forecast} {required ? <span className="pill">{t.predict.forecastRequired}</span> : <span className="muted small">({t.common.optional})</span>}
      </label>
      <div className="row" style={{ flexWrap: 'nowrap' }}>
        <input
          id="prob"
          data-unset={value === null}
          type="range"
          min={1}
          max={99}
          value={value ?? 50}
          onChange={(e) => onChange(Number(e.target.value))}
          aria-describedby="prob-h"
          aria-valuetext={value === null ? t.predict.forecastSkipped : `${value}%`}
        />
        <output htmlFor="prob" className="big-figure" style={{ minWidth: '4ch', fontSize: '1.2rem', opacity: value === null ? 0.4 : 1 }}>
          {value === null ? '—' : `${value}%`}
        </output>
      </div>
      <span id="prob-h" className="hint">{value === null && required ? t.predict.forecastUnset : t.predict.forecastHint}</span>
    </div>
  );
}

/** Gross payout estimate at the current pool if `side` wins after adding `amount` (display only). */
function estimate(m: Market, me: string, side: Side, amount: number): { atRisk: number; gross: number; net: number; alone: boolean } {
  const stakes = m.predictions.map((p) => ({ seq: p.seq, member: p.memberId, side: p.side, amount: p.stake }));
  const pl = pools(stakes);
  const mine = positionOf(m, me)?.stake ?? 0;
  const sidePool = (side === 'yes' ? pl.yes : pl.no) + amount;
  const otherPool = side === 'yes' ? pl.no : pl.yes;
  const total = pl.total + amount;
  const atRisk = mine + amount;
  if (otherPool === 0) return { atRisk, gross: atRisk, net: 0, alone: true };
  const gross = Math.floor((total * atRisk) / sidePool);
  return { atRisk, gross, net: gross - atRisk, alone: false };
}

function PredictPanel({ m }: { m: Market }) {
  const { s, t, run, pending, lang } = useApp();
  const c = s.communities[m.communityId];
  const pos = positionOf(m, s.actingAs);
  const mode = s.proto.probabilityMode;
  const [side, setSide] = useState<Side | null>(pos?.side ?? null);
  const [amount, setAmount] = useState(pos ? 10 : 50);
  const [prob, setProb] = useState<number | null>(null);
  const [showProb, setShowProb] = useState(mode === 'required');
  const [reason, setReason] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const [askForecast, setAskForecast] = useState(false);
  const [sepProb, setSepProb] = useState<number | null>(60);
  const [revise, setRevise] = useState<number | null>(pos?.probability ?? 50);
  if (!c) return null;
  const bal = balance(s, c.id, s.actingAs);
  const cap = c.settings.stakeCap;
  const room = cap - (pos?.stake ?? 0);
  const stakes = m.predictions.map((p) => ({ seq: p.seq, member: p.memberId, side: p.side, amount: p.stake }));
  const mult = (x: Side): string => {
    const v = indicativeMultiplier(stakes, x);
    return v === null ? '—' : `×${fmtDec(v, 2, lang)}`;
  };
  const est = side && amount > 0 ? estimate(m, s.actingAs, side, amount) : null;
  const forecastVisible = mode === 'required' || (mode === 'optional' && showProb);

  const submit = async (): Promise<void> => {
    if (!side) return;
    setErr(null);
    const probability = mode === 'separate' && !pos ? null : forecastVisible ? prob : null;
    const e = await run({ type: 'PLACE', marketId: m.id, side, stake: amount, probability, reason }, pos ? undefined : t.predict.placed);
    if (e) {
      setErr(t.errors[e]);
      return;
    }
    if (pos) return;
    if (mode === 'separate') setAskForecast(true);
    setReason('');
  };

  return (
    <section className="card accent stack" aria-labelledby="predict-h">
      <h2 id="predict-h">{pos ? t.market.yourPosition : t.predict.title}</h2>
      {pos && <YourPosition m={m} />}
      {pos && (
        <form className="stack-sm" onSubmit={(e) => { e.preventDefault(); if (revise !== null) void run({ type: 'REVISE', marketId: m.id, probability: revise }, t.predict.revised); }}>
          <ProbabilityField value={revise} onChange={setRevise} required />
          {pos.probability === null && <p className="small muted">{t.predict2.noForecast}</p>}
          <button type="submit" className="btn ghost small" disabled={pending || revise === pos.probability}>{pos.probability === null ? t.predict2.addForecast : t.predict.revise}</button>
        </form>
      )}
      <form className="stack" onSubmit={(e) => { e.preventDefault(); void submit(); }} noValidate>
        {pos && <h3>{t.predict.addMore}</h3>}
        {!pos && (
          <fieldset>
            <legend className="sr-only">{t.predict.side}</legend>
            <div className="sides">
              <div className="side-cell">
                <button type="button" className="side-btn yes" aria-pressed={side === 'yes'} onClick={() => setSide('yes')} aria-describedby="mult-yes">{t.common.yes}</button>
                <span id="mult-yes" className="sub">{mult('yes')} {t.figures.mult.toLowerCase()}</span>
              </div>
              <div className="side-cell">
                <button type="button" className="side-btn no" aria-pressed={side === 'no'} onClick={() => setSide('no')} aria-describedby="mult-no">{t.common.no}</button>
                <span id="mult-no" className="sub">{mult('no')} {t.figures.mult.toLowerCase()}</span>
              </div>
            </div>
          </fieldset>
        )}
        <div className="field">
          <label htmlFor="amt">{t.predict.amount}</label>
          <div className="chips" role="group" aria-label={t.predict.amount}>
            {[10, 25, 50, 100].filter((x) => x <= room).map((x) => (
              <button key={x} type="button" className="chip" aria-pressed={amount === x} onClick={() => setAmount(x)}>{fmtNum(x, lang)}</button>
            ))}
            <input id="amt" className="amount-input" type="number" inputMode="numeric" min={1} max={room} value={amount} onChange={(e) => setAmount(Math.floor(Number(e.target.value)))} aria-describedby="amt-h" />
          </div>
          <span id="amt-h" className="hint">{t.predict.amountHint(t.points(cap), t.points(bal))}</span>
        </div>
        {est && side && (
          <div className="stack-sm" aria-live="polite">
            <div className="figures three">
              <div className="figure-tile">
                <span className="k">{t.figures.atRisk}</span>
                <span className="v">{fmtNum(est.atRisk, lang)}</span>
                <span className="d">{pos ? t.figures.totalAtRisk(t.points(est.atRisk)) : t.points(est.atRisk)}</span>
              </div>
              <div className="figure-tile">
                <span className="k">{t.figures.gross}</span>
                <span className="v" style={{ color: side === 'yes' ? 'var(--yes)' : 'var(--no)' }}>≈{fmtNum(est.gross, lang)}</span>
                <span className="d">{t.figures.ifWins(sideLabel(t, side))}</span>
              </div>
              <div className="figure-tile">
                <span className="k">{t.figures.net}</span>
                <span className="v">≈+{fmtNum(est.net, lang)}</span>
                <span className="d">{t.figures.ifWins(sideLabel(t, side))}</span>
              </div>
            </div>
            <p className="small muted">{est.alone ? t.figures.refundIfAlone : t.figures.estimate}</p>
          </div>
        )}
        {!pos && mode === 'optional' && !showProb && (
          <div>
            <button type="button" className="btn link" onClick={() => { setShowProb(true); setProb(prob ?? 50); }}>+ {t.predict2.addForecast}</button>
            <p className="small muted">{t.predict2.forecastOptional}</p>
          </div>
        )}
        {!pos && forecastVisible && (
          <div className="stack-sm">
            <ProbabilityField value={prob} onChange={setProb} required={mode === 'required'} />
            {mode === 'optional' && (
              <button type="button" className="btn link small" onClick={() => { setShowProb(false); setProb(null); }}>{t.predict2.removeForecast}</button>
            )}
          </div>
        )}
        {side && prob !== null && forecastVisible && ((side === 'yes' && prob < 50) || (side === 'no' && prob > 50)) && (
          <p className="note small">{t.predict.mismatch(sideLabel(t, side), prob)}</p>
        )}
        {!pos && (
          <details>
            <summary className="small">{m.visibility === 'hidden' ? t.predict.reasonHidden : t.predict.reason}</summary>
            <div className="field" style={{ marginTop: 6 }}>
              <label htmlFor="reason" className="sr-only">{t.market.reason}</label>
              <textarea id="reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={2} />
            </div>
          </details>
        )}
        {err && <p className="err" role="alert">{err}</p>}
        <div className="sticky-action">
          <button type="submit" className={`btn block ${side ?? ''}`} disabled={!side || pending}>
            {pending ? t.common.saving : side ? (pos ? t.predict.add(t.points(amount)) : t.predict.submit(sideLabel(t, side), t.points(amount))) : t.predict.chooseSide}
          </button>
        </div>
      </form>
      <Dialog open={askForecast} onClose={() => setAskForecast(false)} title={t.predict.separateTitle}>
        <ProbabilityField value={sepProb} onChange={setSepProb} required />
        <div className="row">
          <button type="button" className="btn" onClick={() => { if (sepProb !== null) void run({ type: 'REVISE', marketId: m.id, probability: sepProb }, t.predict.revised); setAskForecast(false); }}>
            {t.predict.separateSave}
          </button>
          <button type="button" className="btn ghost" onClick={() => setAskForecast(false)}>{t.predict.separateSkip}</button>
        </div>
      </Dialog>
    </section>
  );
}

export function EvidenceEditor({ items, onChange }: { items: EvidenceDraft[]; onChange: (x: EvidenceDraft[]) => void }) {
  const { t } = useApp();
  const [kind, setKind] = useState<Evidence['kind']>('link');
  const [label, setLabel] = useState('');
  const [url, setUrl] = useState('');
  return (
    <fieldset className="stack-sm">
      <legend>{t.resolve.evidence}</legend>
      {items.length === 0 ? (
        <p className="small muted">{t.resolve.noEvidence}</p>
      ) : (
        <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
          {items.map((e, i) => (
            <li key={i}>
              <span className="pill">{t.resolve.evidenceKind[e.kind]}</span> {e.label} {e.url && <span className="muted mono">{e.url}</span>}{' '}
              <button type="button" className="btn link small" onClick={() => onChange(items.filter((_, j) => j !== i))}>×</button>
            </li>
          ))}
        </ul>
      )}
      <Seg<Evidence['kind']> label={t.resolve.evidence} value={kind} onChange={setKind}
        options={(['link', 'image', 'note'] as const).map((k) => ({ value: k, label: t.resolve.evidenceKind[k] }))} />
      <div className="field">
        <label htmlFor="ev-label">{t.resolve.evidenceLabel}</label>
        <input id="ev-label" type="text" value={label} onChange={(e) => setLabel(e.target.value)} />
      </div>
      {kind === 'link' && (
        <div className="field">
          <label htmlFor="ev-url">{t.resolve.evidenceUrl}</label>
          <input id="ev-url" type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://" />
        </div>
      )}
      {kind === 'image' && <p className="proto-note">{t.resolve.evidenceFile}</p>}
      <button type="button" className="btn ghost small" disabled={!label.trim()} onClick={() => { onChange([...items, { kind, label: label.trim(), url: url.trim() || undefined }]); setLabel(''); setUrl(''); }}>
        + {t.resolve.addEvidence}
      </button>
    </fieldset>
  );
}

function ResolvePanel({ m, fallback }: { m: Market; fallback: boolean }) {
  const { s, t, run, pending } = useApp();
  const [outcome, setOutcome] = useState<Resolution>('yes');
  const [evidence, setEvidence] = useState<EvidenceDraft[]>([]);
  const [eventTime, setEventTime] = useState('');
  const [note, setNote] = useState('');
  const [err, setErr] = useState<string | null>(null);
  return (
    <section className="card stack" aria-labelledby="res-h">
      <h2 id="res-h">{t.resolve.title}</h2>
      {fallback && <p className="note warn small">{t.resolve.adminFallback}</p>}
      <p className="small muted">{t.resolve.hint}</p>
      <div className="field">
        <span className="label">{t.resolve.outcome}</span>
        <Seg<Resolution> label={t.resolve.outcome} value={outcome} onChange={setOutcome}
          options={[{ value: 'yes', label: t.common.yes }, { value: 'no', label: t.common.no }, { value: 'INVALID', label: t.resolve.invalid }]} />
        {outcome === 'INVALID' && <span className="hint">{t.resolve.invalidHint}</span>}
      </div>
      <EvidenceEditor items={evidence} onChange={setEvidence} />
      <div className="field">
        <label htmlFor="evt">{t.resolve.eventTime}</label>
        <input id="evt" type="datetime-local" value={eventTime} max={toLocalInput(s.now)} onChange={(e) => setEventTime(e.target.value)} aria-describedby="evt-h" />
        <span id="evt-h" className="hint">{t.resolve.eventTimeHint}</span>
      </div>
      <div className="field">
        <label htmlFor="rnote">{t.resolve.note}</label>
        <textarea id="rnote" value={note} onChange={(e) => setNote(e.target.value)} rows={2} />
      </div>
      {err && <p className="err" role="alert">{err}</p>}
      <button
        type="button"
        className="btn"
        disabled={pending}
        onClick={async () => {
          const e = await run({ type: 'PROPOSE', marketId: m.id, outcome, evidence, eventTime: eventTime ? fromLocalInput(eventTime) : null, note }, t.resolve.submitted);
          setErr(e ? t.errors[e] : null);
        }}
      >
        {pending ? t.common.saving : t.resolve.submit}
      </button>
    </section>
  );
}

export function EvidenceList({ items }: { items: Evidence[] }) {
  const { t, lang } = useApp();
  const name = useName();
  if (!items.length) return <p className="small muted">{t.resolve.noEvidence}</p>;
  return (
    <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
      {items.map((e) => (
        <li key={e.id}>
          <span className="pill">{t.resolve.evidenceKind[e.kind]}</span> {e.url ? <a href={e.url} target="_blank" rel="noreferrer">{e.label}</a> : e.label}{' '}
          <span className="muted">— {name(e.addedBy)}, {fmtDate(e.at, lang)}</span>
        </li>
      ))}
    </ul>
  );
}

function ProposedPanel({ m }: { m: Market }) {
  const { s, t, run, pending, lang } = useApp();
  const name = useName();
  const r = m.resolution;
  const [reason, setReason] = useState('');
  const [open, setOpen] = useState(false);
  const [more, setMore] = useState<EvidenceDraft[]>([]);
  if (!r) return null;
  const end = disputeWindowEnd(s, m) ?? s.now;
  const canDispute = !!positionOf(m, s.actingAs) && s.actingAs !== r.proposedBy && s.now < end;
  return (
    <section className="card stack" aria-labelledby="prop-h">
      <div className="row between">
        <h2 id="prop-h">{t.resolve.proposedOutcome}</h2>
        <Stamp kind={r.outcome === 'yes' ? 'yes' : r.outcome === 'no' ? 'no' : 'void'}>{sideLabel(t, r.outcome)}</Stamp>
      </div>
      <p className="small muted">{t.resolve.proposedBy(name(r.proposedBy))} · {fmtDate(r.proposedAt, lang)}</p>
      {r.note && <p>“{r.note}”</p>}
      {r.eventTime && <p className="small">{t.resolve.eventTime.replace(/\s*\(.*\)/, '')}: <span className="num">{fmtDate(r.eventTime, lang)}</span></p>}
      <div>
        <h3>{t.resolve.evidenceList}</h3>
        <EvidenceList items={r.evidence} />
      </div>
      <p className="note small">{t.resolve.windowOpen(fmtDate(end, lang))}</p>
      <YourPosition m={m} />
      <div className="row">
        {canDispute && <button type="button" className="btn" onClick={() => setOpen(true)}>{t.dispute.title}</button>}
        <button type="button" className="btn ghost small" onClick={() => void run({ type: 'FINALIZE_NOW', marketId: m.id })}>⏩ {t.resolve.finalizeNow}</button>
      </div>
      {!canDispute && positionOf(m, s.actingAs) && <p className="small muted">{t.dispute.cannot}</p>}
      {s.communities[m.communityId]?.members.includes(s.actingAs) && (
        <details>
          <summary>{t.resolve.addEvidence}</summary>
          <div className="stack-sm" style={{ marginTop: 8 }}>
            <EvidenceEditor items={more} onChange={setMore} />
            <button type="button" className="btn ghost small" disabled={!more.length || pending} onClick={async () => {
              for (const e of more) await run({ type: 'ADD_EVIDENCE', marketId: m.id, evidence: e });
              setMore([]);
            }}>{t.common.save}</button>
          </div>
        </details>
      )}
      <Dialog open={open} onClose={() => setOpen(false)} title={t.dispute.title}>
        <p className="small muted">{t.dispute.hint}</p>
        <div className="field">
          <label htmlFor="dreason">{t.dispute.reason}</label>
          <textarea id="dreason" value={reason} onChange={(e) => setReason(e.target.value)} />
        </div>
        <button type="button" className="btn" disabled={pending} onClick={async () => {
          const e = await run({ type: 'DISPUTE', marketId: m.id, reason }, t.dispute.opened);
          if (!e) setOpen(false);
        }}>{t.dispute.submit}</button>
      </Dialog>
    </section>
  );
}

function DisputePanel({ m }: { m: Market }) {
  const { s, t, run, pending, lang } = useApp();
  const name = useName();
  const r = m.resolution;
  const d = r?.dispute;
  if (!r || !d) return null;
  const rv = d.reviewer;
  const who = rv.kind === 'named' ? t.dispute.reviewer.named(name(rv.memberId)) : rv.kind === 'admin' ? t.dispute.reviewer.admin(name(rv.memberId)) : rv.kind === 'vote' ? t.dispute.reviewer.vote(rv.eligible.length) : t.dispute.reviewer.none;
  const isReviewer = rv.kind !== 'vote' && rv.memberId === s.actingAs;
  const canVote = rv.kind === 'vote' && rv.eligible.includes(s.actingAs);
  const myVote = d.votes[s.actingAs];
  const other: Side = r.outcome === 'yes' ? 'no' : 'yes';
  const decide = (x: Resolution): void => {
    void run(isReviewer ? { type: 'DECIDE', marketId: m.id, decision: x } : { type: 'VOTE', marketId: m.id, vote: x }, isReviewer ? t.dispute.decided : t.dispute.voted);
  };
  return (
    <section className="card stack" aria-labelledby="disp-h">
      <div className="row between">
        <h2 id="disp-h">{t.status.disputed}</h2>
        <Stamp kind="plain">{sideLabel(t, r.outcome)} ?</Stamp>
      </div>
      <p className="small">{t.resolve.proposedBy(name(r.proposedBy))}: <b>{sideLabel(t, r.outcome)}</b></p>
      <p className="small">{t.dispute.openedBy(name(d.by))} · {fmtDate(d.at, lang)}</p>
      <blockquote className="note" style={{ margin: 0 }}>{d.reason}</blockquote>
      <div>
        <h3>{t.resolve.evidenceList}</h3>
        <EvidenceList items={r.evidence} />
      </div>
      <p className="note info small">{who}</p>
      {rv.kind === 'vote' && <p className="small muted">{t.dispute.votes(Object.keys(d.votes).length, rv.eligible.length)}</p>}
      {(isReviewer || (canVote && !myVote)) && (
        <div className="stack-sm">
          <h3>{isReviewer ? t.dispute.decideTitle : t.dispute.voteTitle}</h3>
          {isReviewer && <p className="small muted">{t.dispute.decideHint}</p>}
          <div className="row">
            <button type="button" className={`btn ${r.outcome === 'yes' || r.outcome === 'no' ? r.outcome : ''}`} disabled={pending} onClick={() => decide(r.outcome)}>{t.dispute.keep(sideLabel(t, r.outcome))}</button>
            <button type="button" className={`btn ${other}`} disabled={pending} onClick={() => decide(other)}>{t.dispute.change(sideLabel(t, other))}</button>
            <button type="button" className="btn ghost" disabled={pending} onClick={() => decide('INVALID')}>{t.dispute.invalid}</button>
          </div>
        </div>
      )}
      {myVote && <p className="small">{t.dispute.yourVote}: <b>{sideLabel(t, myVote)}</b></p>}
    </section>
  );
}

function SettlementPanel({ m }: { m: Market }) {
  const { s, t, lang } = useApp();
  const name = useName();
  const st = m.settlement;
  if (!st) return null;
  const me = s.actingAs;
  const pos = positionOf(m, me);
  const got = st.payouts[me] ?? 0;
  const net = pos ? got - pos.stake : 0;
  const text = st.kind === 'WINNER' ? t.settlement.winner(sideLabel(t, st.outcome)) : st.kind === 'ONE_SIDED_REFUND' ? t.settlement.oneSided : st.kind === 'NO_STAKES' ? t.settlement.noStakes : t.settlement.eventVoid;
  const hidden = m.visibility === 'hidden';
  const total = pools(m.predictions.map((p) => ({ seq: p.seq, member: p.memberId, side: p.side, amount: p.stake }))).total;
  return (
    <section className="card stack" aria-labelledby="set-h">
      <div className="row between">
        <h2 id="set-h">{t.settlement.title}</h2>
        <SettlementStamp m={m} />
      </div>
      {m.cancellation && <p className="note">{m.cancellation.reason}</p>}
      <p>{text}</p>
      {pos && (
        <p className="big-figure" style={{ fontSize: '1.2rem' }}>
          {t.settlement.youGot(t.points(got))} <span className="small muted">({t.settlement.youNet(fmtSigned(net, lang))})</span>
        </p>
      )}
      {st.lateRefunds[me] ? <p className="note warn small">{t.settlement.late(t.points(st.lateRefunds[me] ?? 0))}</p> : null}
      <p className="small">
        <span className={`pill ${st.scored ? 'yes' : 'void'}`}>{st.scored ? t.settlement.scored : t.settlement.notScored}</span>{' '}
        {t.settlement.total}: <Pts n={total} />
      </p>
      {hidden ? (
        <p className="small muted">{t.settlement.hiddenOwn}</p>
      ) : (
        <div className="table-wrap">
          <table className="board">
            <caption className="sr-only">{t.settlement.payouts}</caption>
            <thead>
              <tr>
                <th scope="col">{t.boards.member}</th>
                <th scope="col">{t.receipt.side}</th>
                <th scope="col" className="r">{t.boards.staked}</th>
                <th scope="col" className="r">{t.settlement.payouts}</th>
              </tr>
            </thead>
            <tbody>
              {m.predictions.map((p) => (
                <tr key={p.memberId} className={p.memberId === me ? 'me' : ''}>
                  <td><span className="who"><Avatar id={p.memberId} />{name(p.memberId)}</span></td>
                  <td><span className={`pill ${p.side}`}>{sideLabel(t, p.side)}</span></td>
                  <td className="r num">{fmtNum(p.stake, lang)}</td>
                  <td className="r num">{fmtNum(st.payouts[p.memberId] ?? 0, lang)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// ------------------------------------------------------------------------------------------- lists

function Predictions({ m }: { m: Market }) {
  const { s, t, lang } = useApp();
  const name = useName();
  const hidden = m.visibility === 'hidden';
  const rows = hidden ? m.predictions.filter((p) => p.memberId === s.actingAs) : m.predictions;
  return (
    <section aria-labelledby="preds-h" className="stack-sm">
      <h2 id="preds-h" className="section-title">
        {t.market.predictions} <span className="num muted small">{hidden ? '' : m.predictions.length}</span>
      </h2>
      {hidden && <p className="small muted">{t.market.predictionsHidden} {t.visibility.hiddenNotAnonymous}</p>}
      {rows.length === 0 ? (
        !hidden && <p className="small muted">{t.market.emptyPool}</p>
      ) : (
        <div className="table-wrap">
          <table className="board">
            <thead>
              <tr>
                <th scope="col">{t.boards.member}</th>
                <th scope="col">{t.receipt.side}</th>
                <th scope="col" className="r">{t.predict.amount}</th>
                <th scope="col" className="r">{t.receipt.forecast}</th>
                <th scope="col" className="col-reason">{t.market.reason}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((p) => (
                <tr key={p.memberId} className={p.memberId === s.actingAs ? 'me' : ''}>
                  <td>
                    {hidden ? t.market.participant(p.seq + 1) + ` (${t.common.you})` : <span className="who"><Avatar id={p.memberId} />{name(p.memberId)}</span>}
                    {p.reason && <span className="reason-inline">“{p.reason}”</span>}
                  </td>
                  <td><span className={`pill ${p.side}`}>{sideLabel(t, p.side)}</span></td>
                  <td className="r num">{fmtNum(p.stake, lang)}</td>
                  <td className="r num">{p.probability === null ? '—' : `${p.probability}%`}</td>
                  <td className="small col-reason">{p.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Comments({ m }: { m: Market }) {
  const { s, t, run, lang } = useApp();
  const name = useName();
  const [text, setText] = useState('');
  const hidden = m.visibility === 'hidden';
  const order = [...new Set([...m.predictions.map((p) => p.memberId), ...m.comments.map((c) => c.memberId)])];
  const label = (id: string): string => (hidden ? `${t.market.participant(order.indexOf(id) + 1)}${id === s.actingAs ? ` (${t.common.you})` : ''}` : name(id));
  const member = s.communities[m.communityId]?.members.includes(s.actingAs);
  return (
    <section aria-labelledby="com-h" className="stack-sm" id="comments">
      <h2 id="com-h">{t.market.comments}</h2>
      {m.comments.length === 0 && <p className="small muted">{t.market.noComments}</p>}
      <ul className="stack-sm" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {m.comments.map((c) => (
          <li key={c.id} className="card tight flat">
            <div className="row small">
              {hidden ? <Avatar id={null} /> : <Avatar id={c.memberId} />}
              <b>{label(c.memberId)}</b>
              <span className="muted">{fmtRel(c.at, s.now, lang)}</span>
            </div>
            <p>{c.text}</p>
          </li>
        ))}
      </ul>
      {member && (
        <form className="row" style={{ flexWrap: 'nowrap' }} onSubmit={(e) => { e.preventDefault(); void run({ type: 'COMMENT', marketId: m.id, text }).then((err) => { if (!err) setText(''); }); }}>
          <label htmlFor="cmt" className="sr-only">{t.market.comments}</label>
          <input id="cmt" type="text" value={text} onChange={(e) => setText(e.target.value)} placeholder={t.market.commentPlaceholder} />
          <button type="submit" className="btn ghost" disabled={!text.trim()}>{t.market.send}</button>
        </form>
      )}
    </section>
  );
}

function History({ m }: { m: Market }) {
  const { s, t, lang } = useApp();
  const entries = s.log.filter((e) => e.ref === m.id).slice(-12);
  return (
    <details className="card">
      <summary><b>{t.market.activity}</b> <span className="muted small num">({entries.length})</span></summary>
      <ol className="timeline" style={{ marginTop: 12 }}>
        {entries.map((e) => (
          <li key={`${e.communityId}-${e.index}`}>
            <span className="num muted">#{e.index}</span> {t.log[e.type]} <span className="muted">· {fmtDate(e.at, lang)}</span>
            {e.actor && <span className="mono muted small"> · {m.visibility === 'hidden' ? '•••' : e.actor}</span>}
          </li>
        ))}
      </ol>
    </details>
  );
}

function Receipts({ m }: { m: Market }) {
  const { s, t, lang } = useApp();
  const mine = s.receipts.filter((r) => r.marketId === m.id && r.memberId === s.actingAs);
  if (!positionOf(m, s.actingAs)) return null;
  return (
    <section className="card stack-sm" aria-labelledby="rc-h">
      <h2 id="rc-h">{t.market.receipts}</h2>
      {mine.length === 0 ? (
        <p className="small muted">{t.receipt.none}</p>
      ) : (
        <ul className="stack-sm" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {mine.map((r) => (
            <li key={r.id} className="row between small">
              <span>{t.receipt.action[r.action]} · <span className="num">{fmtDate(r.at, lang)}</span></span>
              <Link to={`/c/${m.communityId}/m/${m.id}/receipt/${r.id}`}>🧾 {t.market.viewReceipt}</Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function CancelMarket({ m }: { m: Market }) {
  const { s, t, run, pending } = useApp();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState('');
  const c = s.communities[m.communityId];
  const st = marketStatus(s, m);
  const allowed = (c?.admins.includes(s.actingAs) && !positionOf(m, s.actingAs)) || s.actingAs === m.resolverId;
  if (!allowed || st === 'settled' || st === 'cancelled') return null;
  return (
    <>
      <button type="button" className="btn danger small" onClick={() => setOpen(true)}>{t.market.cancel}</button>
      <Dialog open={open} onClose={() => setOpen(false)} title={t.market.cancelTitle}>
        <p className="small">{t.market.cancelHint}</p>
        <div className="field">
          <label htmlFor="creason">{t.market.cancelReason}</label>
          <textarea id="creason" value={reason} onChange={(e) => setReason(e.target.value)} />
        </div>
        <button type="button" className="btn danger" disabled={pending} onClick={async () => {
          const e = await run({ type: 'CANCEL_MARKET', marketId: m.id, reason }, t.market.cancelled);
          if (!e) setOpen(false);
        }}>{t.market.cancelConfirm}</button>
      </Dialog>
    </>
  );
}

export function ReceiptView({ r, m }: { r: Receipt; m: Market }) {
  const { s, t, tr, lang, toast } = useApp();
  const technical = s.proto.verifyDetail === 'technical';
  return (
    <div className="stack">
      <div className="receipt stack-sm">
        <div className="row between">
          <span className="kicker" style={{ color: 'inherit' }}>YapBet · {t.receipt.title}</span>
          <span className="mono small">{r.id}</span>
        </div>
        <p className="question" style={{ color: 'inherit' }}>{tr(m.question)}</p>
        <hr className="receipt-rule" />
        <p className="small">{t.receipt2.shows}</p>
        <dl className="kv">
          <dt>{t.receipt.side}</dt>
          <dd><span className={`pill ${r.side}`}>{sideLabel(t, r.side)}</span> · <span className="num">{t.points(r.stake)}</span></dd>
          <dt>{t.receipt.forecast}</dt>
          <dd className="num">{r.probability === null ? t.predict.forecastSkipped : `${r.probability}%`}</dd>
          <dt>{t.receipt.time}</dt>
          <dd className="num">{fmtDate(r.at, lang)} · {t.receipt.action[r.action]}</dd>
          <dt>{t.receipt.as}</dt>
          <dd className="mono">{r.pseudonym}</dd>
        </dl>
        <hr className="receipt-rule" />
        <ul className="ticks small">
          <li>{t.receipt.check1}</li>
          <li>{t.receipt.check3}</li>
        </ul>
        <ul className="ticks cross small">
          <li>{t.receipt.cannot1}</li>
        </ul>
      </div>
      <details className="disclosure" open={technical}>
        <summary>{t.receipt2.technical}</summary>
        <div className="stack-sm" style={{ marginTop: 6 }}>
          <p className="proto-note">{t.receipt.mock}</p>
          <ul className="ticks small">
            <li>{t.receipt.check2}</li>
          </ul>
          <ul className="ticks cross small">
            <li>{t.receipt.cannot2}</li>
          </ul>
          <dl className="kv small">
            <dt>{t.receipt.logIndex}</dt>
            <dd className="num">#{r.logIndex}</dd>
            <dt>{t.receipt.entry}</dt>
            <dd className="hash mono">{r.entryHash}</dd>
            <dt>{t.receipt.head}</dt>
            <dd className="hash mono">{r.headHash}</dd>
            <dt>{t.receipt.rules}</dt>
            <dd className="hash mono">{r.rulesHash}</dd>
            <dt>{t.receipt.signature}</dt>
            <dd className="muted">{t.receipt.signatureMock}</dd>
          </dl>
          <p className="small muted">{t.receipt.verifyLater}</p>
        </div>
      </details>
      <button type="button" className="btn ghost small" onClick={() => toast('info', t.receipt.copy)}>{t.receipt.copy}</button>
    </div>
  );
}
