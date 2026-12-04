import { useState, type FormEvent } from 'react';
import { ApiError, type Schemas } from '../api/client';
import { effectOf } from '../api/errors';
import { useComments, useMarket, usePlacePrediction, usePostComment, useProposeResolution, useQuote, useBalance, keys, type Side } from '../api/hooks';
import { useQueryClient } from '@tanstack/react-query';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { fmtMultiplier, parseYap } from '../lib/money';
import { ErrorNote, Pill, Seg, Skeleton, Stamp, Who, Yap } from '../ui/components';
import { Link } from '../ui/router';
import { useToast } from '../ui/toasts';
import { fieldError, useErrorText } from '../ui/useErrorText';
import { NotFound } from './System';
import { ConsentPanel, CreatorTools, DisputeSection, DraftPanel } from './MarketFlows';
import { ReportButton } from '../ui/flows';
import { MarketPool, ResolverLine } from './parts';

export function MarketScreen({ cid, mid }: { cid: string; mid: string }) {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const q = useMarket(mid);
  if (q.isPending) return <Skeleton lines={5} />;
  if (q.error) return (q.error as ApiError).status === 404 ? <NotFound /> : <ErrorNote text={err(q.error)} onRetry={() => void q.refetch()} />;
  const m = q.data;
  const r = m.rules;
  // The read model never lists REPORT for markets (m1.7 §8.3 covers challenges only; markets simply omit it), so a viewer who may
  // comment, i.e. a member of a visible market, may report it (POST /communities/{id}/reports is generic).
  const canReport = m.actions.includes('REPORT') || m.actions.includes('COMMENT');
  return (
    <div className="stack">
      <Link to={`/c/${cid}`} className="small">← {t.community.markets}</Link>
      <header className="stack-sm">
        <div className="row"><Pill tone={m.status === 'OPEN' ? 'acid' : m.status === 'DISPUTED' || m.status === 'PROPOSED' ? 'warn' : ''}>{t.market.status[m.status] ?? m.status}</Pill>
          {m.visibility === 'NAMES_HIDDEN' && <Pill>{t.market.namesHidden}</Pill>}</div>
        <h1 style={{ overflowWrap: 'anywhere' }}>{m.question}</h1>
        <ResolverLine m={m} />
        <p className="small muted row" style={{ gap: 6 }}>{t.market.createdBy} <Who m={m.creator} /></p>
        {m.removed && <div className="note warn">{t.market.removedNote}</div>}
        {m.status === 'PENDING_CONSENT' && <div className="note">{t.market.waitingConsent}</div>}
      </header>
      <section className="card stack-sm" aria-label={t.market.criteria}>
        <dl className="facts">
          <dt>{t.market.criteria}</dt><dd className="pre">{r.yes_criteria}</dd>
          <dt>{t.market.source}</dt><dd className="pre">{r.source}</dd>
          <dt>{t.market.closes}</dt><dd>{fmtDate(ts(r.close_at), lang)}</dd>
          <dt>{t.market.resolveBy}</dt><dd>{fmtDate(ts(r.resolve_by), lang)}</dd>
        </dl>
        <p className="small muted">{t.market.ambiguity[r.ambiguity_rule]}</p>
      </section>
      {m.clarifications.length > 0 && (
        <section className="card stack-sm"><h2>{t.market.clarifications}</h2>{m.clarifications.map((c, i) => <p key={i} className="pre">{c.text}</p>)}</section>
      )}
      <section className="card stack-sm" aria-label={t.market.pool}><h2>{t.market.pool}</h2><MarketPool m={m} /></section>
      <ConsentPanel m={m} />
      <DraftPanel m={m} />
      <Participation m={m} />
      <Outcome m={m} />
      <DisputeSection m={m} />
      <CreatorTools m={m} />
      {m.my_position && <Position m={m} />}
      {m.actions.includes('PREDICT') && !m.participation?.you_are_excluded && <PredictPanel m={m} />}
      {m.actions.includes('PROPOSE') && <ResolvePanel mid={mid} />}
      <Comments mid={mid} cid={cid} canPost={m.actions.includes('COMMENT')} canReport={canReport} />
      {canReport && <div><ReportButton cid={cid} type="MARKET" id={mid} /></div>}
    </div>
  );
}

/** PF-01/PF-02: an excluded member sees only their own status; the creator sees the list; nobody else sees anything. */
export function Participation({ m }: { m: Schemas['Market'] }) {
  const { t } = useI18n();
  const p = m.participation;
  if (!p) return null;
  if (p.you_are_excluded) return <div className="note warn" role="note" data-testid="excluded-note">{t.exclusions.youAre}</div>;
  if (m.creator.is_me && p.excluded_members && p.excluded_members.length > 0) {
    return (
      <section className="card stack-sm" aria-label={t.exclusions.youChose} data-testid="excluded-list">
        <h2>{t.exclusions.youChose}</h2>
        <ul className="list" style={{ listStyle: 'none', padding: 0 }}>{p.excluded_members.map((x) => <li key={x.member_id}><Who m={x} /></li>)}</ul>
      </section>
    );
  }
  return null;
}

function Outcome({ m }: { m: Schemas['Market'] }) {
  const { t, lang } = useI18n();
  const s = m.settlement_summary;
  const res = m.resolution;
  if (s) {
    return (
      <section className="card row between" aria-label={t.market.settled}>
        <span className="kicker">{t.market.settled}</span>
        <Stamp kind={s.outcome === 'YES' ? 'yes' : s.outcome === 'NO' ? 'no' : 'void'}>{t.market.outcome[s.outcome] ?? s.outcome}</Stamp>
      </section>
    );
  }
  if (res) {
    return (
      <section className="card stack-sm">
        <h2>{t.market.proposed}</h2>
        <div className="row"><Stamp kind={res.proposed_outcome === 'YES' ? 'yes' : res.proposed_outcome === 'NO' ? 'no' : 'void'}>{t.market.outcome[res.proposed_outcome]}</Stamp>
          <span className="small muted">{t.market.proposedBy} <Who m={res.proposed_by} /></span></div>
        {res.note && <p className="pre">{res.note}</p>}
        <p className="small muted">{t.market.windowEnds} {fmtDate(ts(res.window_ends_at), lang)}</p>
      </section>
    );
  }
  return null;
}

function Position({ m }: { m: Schemas['Market'] }) {
  const { t } = useI18n();
  const p = m.my_position;
  if (!p) return null;
  return (
    <section className="card stack-sm" aria-label={t.market.myPosition}>
      <h2>{t.market.myPosition}</h2>
      <p>{t.market.stakeOn(p.side === 'YES' ? t.market.yesSide : t.market.noSide, '')} <Yap v={p.total_stake} /></p>
      {p.payout !== undefined && p.outcome !== 'PENDING' && (
        <dl className="facts"><dt>{t.market.payout}</dt><dd><Yap v={p.payout} /></dd>{p.net !== undefined && <><dt>{t.market.net}</dt><dd><Yap v={p.net} signed /></dd></>}</dl>
      )}
    </section>
  );
}

function PredictPanel({ m }: { m: Schemas['Market'] }) {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const { toast } = useToast();
  const qc = useQueryClient();
  const bal = useBalance();
  const place = usePlacePrediction(m.market_id);
  const [side, setSide] = useState<Side>(m.my_position?.side ?? 'YES');
  const [stakeText, setStake] = useState('');
  const [prob, setProb] = useState('');
  const [decl, setDecl] = useState<Schemas['InfluenceDeclaration'] | ''>('');
  const stake = parseYap(stakeText);
  const probN = prob.trim() === '' ? null : Number(prob);
  const probOk = probN === null || (Number.isInteger(probN) && probN >= 1 && probN <= 99);
  const quote = useQuote(m.market_id, side, stake !== null && stake !== '0' ? stake : null);
  const loc = lang === 'ru' ? 'ru-RU' : 'en-GB';
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    if (!stake || stake === '0' || !probOk) return;
    place.mutate(
      { side, stake, probability: probN, ...(decl ? { influence_declaration: decl } : {}) },
      {
        onSuccess: () => { toast('ok', t.market.placed); setStake(''); setProb(''); },
        onError: (x) => { if (effectOf(x) === 'refetch-balance') void qc.invalidateQueries({ queryKey: keys.balance }); },
      },
    );
  };
  const needDecl = place.error instanceof ApiError && (place.error.code === 'INFLUENCE_DECLARATION_REQUIRED' || place.error.code === 'INFLUENCE_DECLARATION_CONFLICT');
  const q = quote.data;
  return (
    <form className="card stack" onSubmit={submit} noValidate aria-label={t.market.predict}>
      <h2>{m.my_position ? t.market.addMore : t.market.predict}</h2>
      <div className="field">
        <span className="label" id="side-l">{t.market.pickSide}</span>
        <div className="seg sides" role="group" aria-labelledby="side-l">
          {(['YES', 'NO'] as const).map((s) => (
            <button key={s} type="button" data-side={s} aria-pressed={side === s} disabled={!!m.my_position && m.my_position.side !== s} onClick={() => setSide(s)}>{s === 'YES' ? t.market.yesSide : t.market.noSide}</button>
          ))}
        </div>
      </div>
      <div className="field">
        <label htmlFor="stake">{t.market.stake}</label>
        <input id="stake" inputMode="decimal" autoComplete="off" value={stakeText} onChange={(e) => setStake(e.target.value)} aria-invalid={(stakeText !== '' && !stake) || !!fieldError(place.error, '/stake', t)} />
        {stakeText !== '' && !stake && <span className="error">{t.errors['INVALID_FORMAT']}</span>}
        {fieldError(place.error, '/stake', t) && <span className="error">{fieldError(place.error, '/stake', t)}</span>}
        {bal.data && <span className="hint">{t.balance.available}: <Yap v={bal.data.balance.available} coin={false} /></span>}
      </div>
      {/* PF-05: the probability is optional and collapsed; the stake works without it. */}
      <details className="disclosure">
        <summary>{t.market.probToggle} ({t.common.optional})</summary>
        <div className="field">
          <label htmlFor="prob">{t.market.probLabel}</label>
          <input id="prob" inputMode="numeric" value={prob} onChange={(e) => setProb(e.target.value.replace(/\D/g, '').slice(0, 2))} aria-invalid={!probOk} />
          <span className="hint">{t.market.probHint}</span>
        </div>
      </details>
      {needDecl && (
        <div className="field">
          <label htmlFor="decl">{t.market.influence}</label>
          <select id="decl" value={decl} onChange={(e) => setDecl(e.target.value as typeof decl)}>
            <option value="">{t.create.pick}</option><option value="YES">{t.common.yes}</option><option value="NO">{t.common.no}</option><option value="UNSURE">{t.market.unsure}</option>
          </select>
        </div>
      )}
      {q && (
        <div className="stack-sm" aria-live="polite" data-testid="quote">
          <div className="row between"><span className="muted">{t.market.risk}</span><Yap v={q.amount_at_risk} /></div>
          {q.basis === 'NONE' ? <p className="small muted">{t.market.quoteNone[q.reason]}</p> : (
            <>
              <div className="row between"><span className="muted">{t.market.estPayout}</span><Yap v={q.estimated_gross_payout} /> </div>
              <div className="row between"><span className="muted">{t.market.estGain}</span><Yap v={q.estimated_net_gain} signed /><span className="small muted">{fmtMultiplier(q.estimated_multiplier, loc)}</span></div>
              <p className="small muted">{t.market.estNote}</p>
            </>
          )}
        </div>
      )}
      {place.error && <ErrorNote text={err(place.error)} onRetry={place.error instanceof ApiError && place.error.isUnknownOutcome ? () => place.mutate({ side, stake: stake ?? '0', probability: probN }) : undefined} />}
      <button className="btn primary" type="submit" disabled={place.isPending || !stake || stake === '0' || !probOk} aria-disabled={place.isPending || !stake || !probOk}>{place.isPending ? t.common.saving : t.market.place}</button>
    </form>
  );
}

function ResolvePanel({ mid }: { mid: string }) {
  const { t } = useI18n();
  const err = useErrorText();
  const propose = useProposeResolution(mid);
  const [outcome, setOutcome] = useState<'YES' | 'NO' | 'INVALID'>('YES');
  const [ev, setEv] = useState('');
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    const text = ev.trim();
    const evidence: Schemas['EvidenceInput'][] = /^https?:\/\//.test(text) ? [{ kind: 'LINK', url: text }] : text ? [{ kind: 'NOTE', text }] : [];
    propose.mutate({ outcome, evidence, event_time: null });
  };
  return (
    <form className="card stack" onSubmit={submit}>
      <h2>{t.market.resolveTitle}</h2>
      <p className="muted">{t.market.resolveLead}</p>
      <Seg<'YES' | 'NO' | 'INVALID'> label={t.market.proposed} value={outcome} onChange={setOutcome} options={[{ value: 'YES', label: t.market.outcome['YES'] ?? 'YES' }, { value: 'NO', label: t.market.outcome['NO'] ?? 'NO' }, { value: 'INVALID', label: t.market.outcome['INVALID'] ?? 'INVALID' }]} />
      <div className="field"><label htmlFor="ev">{t.market.resolveEvidence}</label><textarea id="ev" value={ev} onChange={(e) => setEv(e.target.value)} /></div>
      {propose.error && <ErrorNote text={err(propose.error)} />}
      <button className="btn primary" type="submit" disabled={propose.isPending}>{t.market.resolveSubmit}</button>
    </form>
  );
}

function Comments({ mid, cid, canPost, canReport }: { mid: string; cid: string; canPost: boolean; canReport: boolean }) {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const q = useComments(mid);
  const post = usePostComment(mid);
  const [text, setText] = useState('');
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    if (!text.trim()) return;
    post.mutate({ text: text.trim() }, { onSuccess: () => setText('') });
  };
  return (
    <section className="card stack-sm" aria-label={t.market.comments}>
      <h2>{t.market.comments}</h2>
      {q.isPending ? <Skeleton lines={2} /> : q.items.length === 0 ? <p className="muted">{t.market.noComments}</p> : (
        <div className="stack-sm">
          {q.items.map((c) => (
            <article key={c.comment_id} className="comment">
              <div className="small muted row">
                {c.author_kind === 'MEMBER' ? <Who m={c.author} /> : <span>{c.author_pseudonym}</span>}
                <span>{fmtDate(ts(c.created_at), lang)}</span>
              </div>
              {c.state === 'VISIBLE' && canReport && !c.is_mine && <ReportButton cid={cid} type="COMMENT" id={c.comment_id} />}
              {c.state === 'VISIBLE' ? <p>{c.text}</p> : <p className="muted">{c.state === 'REMOVED' ? t.market.removed : t.market.deleted}</p>}
            </article>
          ))}
        </div>
      )}
      {canPost && (
        <form className="stack-sm" onSubmit={submit}>
          <label className="sr-only" htmlFor="cm">{t.market.commentPlaceholder}</label>
          <textarea id="cm" placeholder={t.market.commentPlaceholder} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} />
          {post.error && <ErrorNote text={err(post.error)} />}
          <button className="btn small" type="submit" style={{ alignSelf: 'flex-start' }} disabled={post.isPending || !text.trim()}>{t.market.commentPost}</button>
        </form>
      )}
      {q.hasNextPage && <button className="btn small" onClick={() => void q.fetchNextPage()}>{t.common.more}</button>}
    </section>
  );
}
