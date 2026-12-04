import { useState, type FormEvent, type ReactNode } from 'react';
import { useCommunity, useCreateChallenge, useCreateMarket, useMembers } from '../api/hooks';
import { ApiError, type Schemas } from '../api/client';
import { useI18n } from '../i18n';
import { fromLocalInput, toLocalInput } from '../lib/format';
import { parseYap } from '../lib/money';
import { serverNow } from '../lib/serverTime';
import { ErrorNote, Seg, Skeleton } from '../ui/components';
import { Link, go } from '../ui/router';
import { fieldError, useErrorText } from '../ui/useErrorText';

const DAY = 86_400_000;

function Field({ id, label, hint, error, children }: { id: string; label: string; hint?: string; error?: string | undefined; children: ReactNode }) {
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children}
      {hint && <span className="hint">{hint}</span>}
      {error && <span className="error">{error}</span>}
    </div>
  );
}

/** Create: one screen with a market/challenge switch (alpha-rescope §7 row 5). */
export function Create({ cid, kind, opponent }: { cid: string; kind: 'market' | 'challenge'; opponent: string | null }) {
  const { t } = useI18n();
  const c = useCommunity(cid);
  const members = useMembers(cid);
  if (c.isPending || members.isPending) return <Skeleton lines={5} />;
  const active = members.data?.filter((m) => m.member.status === 'ACTIVE').length ?? 0;
  const switchTo = (k: 'market' | 'challenge'): void => go(`/c/${cid}/new?kind=${k}`, { replace: true });
  return (
    <div className="stack">
      <Link to={`/c/${cid}`} className="small">← {c.data?.name ?? t.common.back}</Link>
      <Seg<'market' | 'challenge'> label={t.create.switch} value={kind} onChange={switchTo} options={[{ value: 'market', label: t.community.newMarket }, { value: 'challenge', label: t.community.dare }]} />
      {active < 2 && <div className="note warn" role="note">{t.create.tooSmall}</div>}
      {kind === 'market' ? <MarketForm cid={cid} members={members.data ?? []} /> : <ChallengeForm cid={cid} members={members.data ?? []} opponent={opponent} />}
    </div>
  );
}

type Member = Schemas['Member'];

function Held() {
  const { t } = useI18n();
  return <div className="note warn" role="status">{t.create.held}</div>;
}

function MarketForm({ cid, members }: { cid: string; members: Member[] }) {
  const { t } = useI18n();
  const err = useErrorText();
  const create = useCreateMarket(cid);
  const me = members.find((m) => m.member.is_me);
  const [f, setF] = useState({
    question: '', yes_criteria: '', source: '',
    close_at: toLocalInput(serverNow() + 7 * DAY), resolve_by: toLocalInput(serverNow() + 9 * DAY),
    resolver: me?.member.member_id ?? '', reviewer: '', ambiguity: 'RESOLVER_DECIDES' as Schemas['AmbiguityRule'], visibility: 'OPEN' as Schemas['Visibility'], subject: '', ok: false, influence: '' as Schemas['InfluenceDeclaration'] | '', excluded: [] as string[],
  });
  const [held, setHeld] = useState(false);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]): void => setF((p) => ({ ...p, [k]: v }));
  const excludable = members.filter((m) => m.member.status === 'ACTIVE' && !m.member.is_me && m.member.member_id !== f.resolver && m.member.member_id !== f.reviewer);
  const toggleExcluded = (id: string, on: boolean): void => setF((p) => ({ ...p, excluded: on ? [...p.excluded, id] : p.excluded.filter((x) => x !== id) }));
  const exField = create.error instanceof ApiError ? create.error.fieldErrors.find((x) => x.pointer.startsWith('/excluded_member_ids')) : undefined;
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    const close = fromLocalInput(f.close_at);
    const resolve = fromLocalInput(f.resolve_by);
    if (!close || !resolve || !f.ok) return;
    create.mutate(
      {
        question: f.question.trim(), yes_criteria: f.yes_criteria.trim(), source: f.source.trim(), close_at: close, resolve_by: resolve,
        ...(f.resolver ? { resolver_member_id: f.resolver } : {}), reviewer_member_id: f.reviewer || null, subject_member_id: f.subject || null,
        ambiguity_rule: f.ambiguity, visibility: f.visibility, prohibited_categories_confirmed: true,
        ...(f.influence ? { influence_declaration: f.influence } : {}),
        // PF-01/PF-02: the creator, resolver and reviewer cannot be excluded; the list is fixed at creation
        ...(excludable.some((m) => f.excluded.includes(m.member.member_id)) ? { excluded_member_ids: excludable.map((m) => m.member.member_id).filter((id) => f.excluded.includes(id)) } : {}),
      },
      { onSuccess: (r) => ('market_id' in r ? go(`/c/${cid}/m/${r.market_id}`) : setHeld(true)) },
    );
  };
  const fe = (p: string): string | undefined => fieldError(create.error, p, t);
  return (
    <form className="stack" onSubmit={submit} noValidate>
      <h1>{t.create.marketTitle}</h1>
      {held && <Held />}
      <Field id="q" label={t.create.question} hint={t.create.questionHint} error={fe('/question')}><textarea id="q" value={f.question} onChange={(e) => set('question', e.target.value)} aria-invalid={!!fe('/question')} /></Field>
      <Field id="yc" label={t.create.yesCriteria} error={fe('/yes_criteria')}><textarea id="yc" value={f.yes_criteria} onChange={(e) => set('yes_criteria', e.target.value)} /></Field>
      <Field id="src" label={t.create.source} error={fe('/source')}><input id="src" value={f.source} onChange={(e) => set('source', e.target.value)} /></Field>
      <div className="grid2">
        <Field id="ca" label={t.create.closeAt} error={fe('/close_at')}><input id="ca" type="datetime-local" value={f.close_at} onChange={(e) => set('close_at', e.target.value)} /></Field>
        <Field id="rb" label={t.create.resolveBy} error={fe('/resolve_by')}><input id="rb" type="datetime-local" value={f.resolve_by} onChange={(e) => set('resolve_by', e.target.value)} /></Field>
      </div>
      <Field id="rs" label={t.create.resolver} hint={t.create.resolverHint} error={fe('/resolver_member_id')}>
        <select id="rs" value={f.resolver} onChange={(e) => set('resolver', e.target.value)}>
          {members.map((m) => <option key={m.member.member_id} value={m.member.member_id}>{m.member.display_name}{m.member.is_me ? ` (${t.common.you})` : ''}</option>)}
        </select>
      </Field>
      <Field id="rv" label={t.create.reviewer} error={fe('/reviewer_member_id')}>
        <select id="rv" value={f.reviewer} onChange={(e) => set('reviewer', e.target.value)}>
          <option value="">{t.create.noReviewer}</option>
          {members.filter((m) => m.member.member_id !== f.resolver).map((m) => <option key={m.member.member_id} value={m.member.member_id}>{m.member.display_name}</option>)}
        </select>
      </Field>
      <Field id="sj" label={t.create.subject} hint={t.create.subjectHint} error={fe('/subject_member_id')}>
        <select id="sj" value={f.subject} onChange={(e) => set('subject', e.target.value)}>
          <option value="">{t.create.noSubject}</option>
          {members.filter((m) => !m.member.is_me).map((m) => <option key={m.member.member_id} value={m.member.member_id}>{m.member.display_name}</option>)}
        </select>
      </Field>
      <Field id="am" label={t.create.ambiguity}>
        <select id="am" value={f.ambiguity} onChange={(e) => set('ambiguity', e.target.value as Schemas['AmbiguityRule'])}>
          <option value="RESOLVER_DECIDES">{t.market.ambiguity['RESOLVER_DECIDES']}</option>
          <option value="INVALID">{t.market.ambiguity['INVALID']}</option>
        </select>
      </Field>
      <Field id="vis" label={t.create.visibility}>
        <select id="vis" value={f.visibility} onChange={(e) => set('visibility', e.target.value as Schemas['Visibility'])}>
          <option value="OPEN">{t.create.visOpen}</option>
          <option value="NAMES_HIDDEN">{t.create.visHidden}</option>
        </select>
      </Field>
      {(f.resolver === me?.member.member_id || create.error) && (
        <Field id="inf" label={t.market.influence} error={create.error && (create.error as { code?: string }).code?.startsWith('INFLUENCE') ? err(create.error) : undefined}>
          <select id="inf" value={f.influence} onChange={(e) => set('influence', e.target.value as typeof f.influence)}>
            <option value="">{t.create.pick}</option><option value="YES">{t.common.yes}</option><option value="NO">{t.common.no}</option><option value="UNSURE">{t.market.unsure}</option>
          </select>
        </Field>
      )}
      {excludable.length > 0 && (
        <fieldset className="field" data-testid="exclusions">
          <legend className="label">{t.exclusions.title}</legend>
          <span className="hint">{t.exclusions.hint} {t.exclusions.max}</span>
          {excludable.map((m) => {
            const id = m.member.member_id;
            const on = f.excluded.includes(id);
            return (
              <label key={id} className="check">
                <input type="checkbox" checked={on} disabled={!on && f.excluded.length >= 20} onChange={(e) => toggleExcluded(id, e.target.checked)} /> <span>{m.member.display_name}</span>
              </label>
            );
          })}
          {exField && <span className="error">{t.errors[exField.code] ?? t.errors['VALIDATION_FAILED']}</span>}
        </fieldset>
      )}
      <label className="check"><input type="checkbox" checked={f.ok} onChange={(e) => set('ok', e.target.checked)} /> <span>{t.create.prohibited}</span></label>
      {create.error && <ErrorNote text={err(create.error)} />}
      <button className="btn primary" type="submit" disabled={create.isPending || !f.ok || !f.question.trim() || members.filter((m) => m.member.status === 'ACTIVE').length < 2}>{create.isPending ? t.common.saving : t.create.submit}</button>
    </form>
  );
}

function ChallengeForm({ cid, members, opponent }: { cid: string; members: Member[]; opponent: string | null }) {
  const { t } = useI18n();
  const err = useErrorText();
  const create = useCreateChallenge(cid);
  const others = members.filter((m) => !m.member.is_me);
  const [f, setF] = useState({
    opponent: opponent && others.some((m) => m.member.member_id === opponent) ? opponent : '',
    claim: '', yes_criteria: '', source: '', side: 'YES' as Schemas['Side'], my: '', theirs: '',
    accept: toLocalInput(serverNow() + 3 * DAY), close: toLocalInput(serverNow() + 10 * DAY), arbiter: '', ok: false,
  });
  const [held, setHeld] = useState(false);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]): void => setF((p) => ({ ...p, [k]: v }));
  const my = parseYap(f.my);
  const theirs = parseYap(f.theirs);
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    const accept = fromLocalInput(f.accept);
    const close = fromLocalInput(f.close);
    if (!my || !theirs || !accept || !close || !f.opponent || !f.ok) return;
    create.mutate(
      {
        opponent_member_id: f.opponent, claim: f.claim.trim(), yes_criteria: f.yes_criteria.trim(), source: f.source.trim(), proposer_side: f.side,
        proposer_stake: my, asked_stake: theirs, accept_deadline: accept, close_at: close, arbiter_member_id: f.arbiter || null, probability: null, prohibited_categories_confirmed: true,
      },
      { onSuccess: (r) => ('challenge_id' in r ? go(`/c/${cid}/ch/${r.challenge_id}`) : setHeld(true)) },
    );
  };
  const fe = (p: string): string | undefined => fieldError(create.error, p, t);
  return (
    <form className="stack" onSubmit={submit} noValidate>
      <h1>{t.create.challengeTitle}</h1>
      {held && <Held />}
      <Field id="op" label={t.create.opponent} error={fe('/opponent_member_id')}>
        <select id="op" value={f.opponent} onChange={(e) => set('opponent', e.target.value)}>
          <option value="">{t.create.pick}</option>
          {others.map((m) => <option key={m.member.member_id} value={m.member.member_id}>{m.member.display_name}</option>)}
        </select>
      </Field>
      <Field id="cl" label={t.create.claim} error={fe('/claim')}><textarea id="cl" value={f.claim} onChange={(e) => set('claim', e.target.value)} /></Field>
      <Field id="cyc" label={t.create.yesCriteria} error={fe('/yes_criteria')}><textarea id="cyc" value={f.yes_criteria} onChange={(e) => set('yes_criteria', e.target.value)} /></Field>
      <Field id="csrc" label={t.create.source} error={fe('/source')}><input id="csrc" value={f.source} onChange={(e) => set('source', e.target.value)} /></Field>
      <div className="field">
        <span className="label">{t.create.mySide}</span>
        <div className="seg sides" role="group" aria-label={t.create.mySide}>
          {(['YES', 'NO'] as const).map((s) => <button key={s} type="button" data-side={s} aria-pressed={f.side === s} onClick={() => set('side', s)}>{s === 'YES' ? t.market.yesSide : t.market.noSide}</button>)}
        </div>
      </div>
      <div className="grid2">
        <Field id="ms" label={t.create.myStake} error={fe('/proposer_stake') ?? (f.my && !my ? t.errors['INVALID_FORMAT'] : undefined)}><input id="ms" inputMode="decimal" value={f.my} onChange={(e) => set('my', e.target.value)} /></Field>
        <Field id="ts" label={t.create.askedStake} error={fe('/asked_stake') ?? (f.theirs && !theirs ? t.errors['INVALID_FORMAT'] : undefined)}><input id="ts" inputMode="decimal" value={f.theirs} onChange={(e) => set('theirs', e.target.value)} /></Field>
      </div>
      <div className="grid2">
        <Field id="ab" label={t.create.acceptBy} error={fe('/accept_deadline')}><input id="ab" type="datetime-local" value={f.accept} onChange={(e) => set('accept', e.target.value)} /></Field>
        <Field id="ce" label={t.challenge.closeAt} error={fe('/close_at')}><input id="ce" type="datetime-local" value={f.close} onChange={(e) => set('close', e.target.value)} /></Field>
      </div>
      <Field id="ar" label={t.create.arbiter}>
        <select id="ar" value={f.arbiter} onChange={(e) => set('arbiter', e.target.value)}>
          <option value="">{t.create.noArbiter}</option>
          {others.filter((m) => m.member.member_id !== f.opponent).map((m) => <option key={m.member.member_id} value={m.member.member_id}>{m.member.display_name}</option>)}
        </select>
      </Field>
      <label className="check"><input type="checkbox" checked={f.ok} onChange={(e) => set('ok', e.target.checked)} /> <span>{t.create.prohibited}</span></label>
      {create.error && <ErrorNote text={err(create.error)} />}
      <button className="btn primary" type="submit" disabled={create.isPending || !f.ok || !my || !theirs || !f.opponent || !f.claim.trim()}>{create.isPending ? t.common.saving : t.create.sendDare}</button>
    </form>
  );
}
