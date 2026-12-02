/**
 * Prototype state transitions. Every user action goes through validate() then reduce(), so the mocked flows,
 * the seed data and the tests all use the same rules. This is NOT a production domain model or API.
 */
import { accept as acceptChallenge, consentToCancel, newBook, resolveChallenge, validateTerms, voidOpen, type ChallengeBook } from '../domain/challenge';
import { settleWithCutoff, type Resolution, type Side } from '../domain/pool';
import type {
  AppState, ChainInfo, Challenge, Community, LedgerEntry, Dispute, ErrorCode, Evidence, LedgerKind, LogType, Market, MemberId,
  Prediction, ProtoSettings, ReviewerKind, Text, Visibility,
} from './types';
import { MIN_DEPOSIT, NETWORK_FEE, WELCOME_GRANT, demoAddress, demoTxIds } from './money';
import { DAY, HOUR, looksProhibited, mockHash, sum } from './util';

export { WELCOME_GRANT };
/** Simulated network: a withdrawal is "sent" when requested and "confirmed" (final) once the clock moves. */
export const SIMULATED_FINALITY_MS = 60_000;
export const CHALLENGE_RESPONSE_WINDOW = 48 * HOUR;
export const VOTE_WINDOW = 48 * HOUR;
export const HIDDEN_MIN_MEMBERS = 4;
export const HIDDEN_MIN_PREDICTORS = 3;
export const HIDDEN_BATCH = 30 * 60_000;

// ----------------------------------------------------------------------------------------------- actions

export interface MarketDraft {
  /** Seed data only: a readable id. The UI never sets it. */
  id?: string;
  communityId: string;
  question: string;
  criteria: string;
  source: string;
  ambiguity: 'invalid' | 'resolver';
  resolverId: MemberId;
  reviewerId: MemberId | null;
  subjectId: MemberId | null;
  closeAt: number;
  resolveBy: number;
  visibility: Visibility;
}

export interface ChallengeDraft {
  /** Seed data only: a readable id. */
  id?: string;
  communityId: string;
  opponentId: MemberId;
  claim: string;
  criteria: string;
  side: Side;
  a: number;
  c: number;
  acceptDeadline: number;
  closeAt: number;
  arbiterId: MemberId | null;
  probability: number | null;
}

export type EvidenceDraft = Pick<Evidence, 'kind' | 'label' | 'url'>;

export type Action =
  | { type: 'ONBOARD'; name: string }
  | { type: 'JOIN'; communityId: string }
  | { type: 'PLACE'; marketId: string; side: Side; stake: number; probability: number | null; reason: string }
  | { type: 'REVISE'; marketId: string; probability: number }
  | { type: 'CREATE_MARKET'; draft: MarketDraft }
  | { type: 'CLARIFY'; marketId: string; text: string }
  | { type: 'COMMENT'; marketId: string; text: string }
  | { type: 'PROPOSE'; marketId: string; outcome: Resolution; evidence: EvidenceDraft[]; eventTime: number | null; note: string }
  | { type: 'ADD_EVIDENCE'; marketId: string; evidence: EvidenceDraft }
  | { type: 'DISPUTE'; marketId: string; reason: string }
  | { type: 'DECIDE'; marketId: string; decision: Resolution }
  | { type: 'VOTE'; marketId: string; vote: Resolution }
  | { type: 'FINALIZE_NOW'; marketId: string }
  | { type: 'CANCEL_MARKET'; marketId: string; reason: string }
  | { type: 'CREATE_CHALLENGE'; draft: ChallengeDraft }
  | { type: 'ACCEPT_CHALLENGE'; challengeId: string; amount: number; probability: number | null }
  | { type: 'DECLINE_CHALLENGE'; challengeId: string }
  | { type: 'WITHDRAW_CHALLENGE'; challengeId: string }
  | { type: 'CANCEL_CONSENT'; challengeId: string }
  | { type: 'PROPOSE_CHALLENGE'; challengeId: string; outcome: Resolution; evidence: EvidenceDraft[] }
  | { type: 'RESPOND_CHALLENGE'; challengeId: string; response: 'confirmed' | 'disagreed' }
  | { type: 'ARBITER_DECIDE'; challengeId: string; decision: Resolution }
  | { type: 'UPDATE_SETTINGS'; communityId: string; patch: Partial<Community['settings']> }
  | { type: 'TICK'; ms: number }
  | { type: 'ACT_AS'; memberId: MemberId }
  | { type: 'PROTO'; patch: Partial<ProtoSettings> }
  /** Prototype only: a simulated deposit from the member's own wallet arrives (already final). */
  | { type: 'DEPOSIT'; amount: number }
  /** Withdrawal of `amount` yip to the registered address; the network fee is deducted from it. */
  | { type: 'WITHDRAW'; amount: number };

// ----------------------------------------------------------------------------------------------- selectors

/** Available YAP (yip): one balance per member across all communities (REQ-B2). */
export function balance(s: AppState, memberId: MemberId): number {
  return sum(s.ledger.filter((e) => e.memberId === memberId).map((e) => e.delta));
}

/** YAP locked in open predictions and challenges (yip). */
export function locked(s: AppState, memberId: MemberId): number {
  let out = 0;
  for (const e of s.ledger) {
    if (e.memberId !== memberId) continue;
    if (e.ref.type === 'market') {
      const m = s.markets[e.ref.id];
      if (m && !m.settlement && !m.cancellation) out -= e.delta;
    } else if (e.ref.type === 'challenge') {
      const ch = s.challenges[e.ref.id];
      if (ch && (ch.book.state === 'OPEN' || ch.book.state === 'ACCEPTED')) out -= e.delta;
    }
  }
  return out;
}

export function memberAddress(s: AppState, memberId: MemberId): string {
  return memberId === s.me ? s.wallet.withdrawalAddress : demoAddress(`member|${memberId}`);
}

export function isMember(s: AppState, communityId: string, memberId: MemberId): boolean {
  return s.communities[communityId]?.members.includes(memberId) ?? false;
}

export type MarketStatus = 'open' | 'closed' | 'proposed' | 'disputed' | 'settled' | 'cancelled';

export function marketStatus(s: AppState, m: Market): MarketStatus {
  if (m.cancellation) return 'cancelled';
  if (m.settlement) return 'settled';
  if (m.resolution?.dispute && m.resolution.dispute.decision === null) return 'disputed';
  if (m.resolution) return 'proposed';
  return s.now >= m.closeAt ? 'closed' : 'open';
}

export function positionOf(m: Market, memberId: MemberId): Prediction | undefined {
  return m.predictions.find((p) => p.memberId === memberId);
}

export function disputeWindowEnd(s: AppState, m: Market): number | null {
  if (!m.resolution) return null;
  const c = s.communities[m.communityId];
  return m.resolution.proposedAt + (c?.settings.disputeWindowHours ?? 48) * HOUR;
}

export function canResolverPredict(s: AppState, m: Market): boolean {
  const c = s.communities[m.communityId];
  return m.visibility === 'open' && (c?.settings.allowResolverPositions ?? false);
}

/** Members eligible to decide a dispute: no position, not resolver, not subject, not the proposer. */
export function eligibleDeciders(s: AppState, m: Market): MemberId[] {
  const c = s.communities[m.communityId];
  if (!c) return [];
  return c.members.filter(
    (id) => !positionOf(m, id) && id !== m.resolverId && id !== m.subjectId && id !== m.resolution?.proposedBy,
  );
}

export function chooseReviewer(s: AppState, m: Market): Dispute['reviewer'] {
  const eligible = eligibleDeciders(s, m);
  const c = s.communities[m.communityId];
  if (m.reviewerId && eligible.includes(m.reviewerId)) return { kind: 'named', memberId: m.reviewerId, eligible };
  const admin = c?.admins.find((a) => eligible.includes(a));
  if (admin) return { kind: 'admin', memberId: admin, eligible };
  if (eligible.length >= 2) return { kind: 'vote', memberId: null, eligible };
  return { kind: 'none' as ReviewerKind, memberId: null, eligible };
}

/** Hidden Identity aggregates use only predictions accepted before the last 30-minute batch boundary. */
export function hiddenBatchCutoff(s: AppState, m: Market): number {
  if (s.now >= m.closeAt) return m.closeAt;
  return Math.floor(s.now / HIDDEN_BATCH) * HIDDEN_BATCH;
}

export function challengeStatus(s: AppState, ch: Challenge):
  | 'open' | 'expired' | 'declined' | 'withdrawn' | 'cancelled' | 'running' | 'awaiting_outcome'
  | 'awaiting_response' | 'disagreed' | 'settled' | 'void' {
  const st = ch.book.state;
  if (st === 'OPEN') return s.now >= ch.acceptDeadline ? 'expired' : 'open';
  if (st === 'EXPIRED') return 'expired';
  if (st === 'DECLINED') return 'declined';
  if (st === 'WITHDRAWN') return 'withdrawn';
  if (st === 'VOID_MUTUAL') return 'cancelled';
  if (st === 'SETTLED') return 'settled';
  if (st === 'VOID_EVENT') return 'void';
  if (s.now < ch.closeAt) return 'running';
  if (!ch.proposal) return 'awaiting_outcome';
  if (ch.proposal.response === 'disagreed') return 'disagreed';
  return 'awaiting_response';
}

// ----------------------------------------------------------------------------------------------- helpers

function pseudonym(communityId: string, memberId: MemberId): string {
  return `M-${mockHash(`${communityId}:${memberId}`).slice(0, 6)}`;
}

function appendLog(s: AppState, communityId: string, type: LogType, ref: string | null, actor: MemberId | null): AppState {
  const prev = [...s.log].reverse().find((e) => e.communityId === communityId);
  const index = prev ? prev.index + 1 : 0;
  const prevHash = prev ? prev.hash : '0'.repeat(64);
  const actorP = actor ? pseudonym(communityId, actor) : null;
  const hash = mockHash(`${prevHash}|${index}|${type}|${ref ?? ''}|${actorP ?? ''}|${s.now}`);
  return { ...s, log: [...s.log, { index, communityId, at: s.now, type, ref, actor: actorP, prevHash, hash }] };
}

function post(s: AppState, communityId: string | null, memberId: MemberId, delta: number, kind: LedgerKind, ref: LedgerEntry['ref'], chain?: ChainInfo): AppState {
  if (delta === 0) return s;
  const id = `L${s.ledger.length + 1}`;
  return { ...s, ledger: [...s.ledger, { id, communityId, memberId, at: s.now, delta, kind, ref, ...(chain ? { chain } : {}) }] };
}

function putMarket(s: AppState, m: Market): AppState {
  return { ...s, markets: { ...s.markets, [m.id]: m } };
}

function putChallenge(s: AppState, ch: Challenge): AppState {
  return { ...s, challenges: { ...s.challenges, [ch.id]: ch } };
}

function evidenceFrom(s: AppState, drafts: EvidenceDraft[], by: MemberId, salt: string): Evidence[] {
  return drafts.map((d, i) => ({
    id: `E${s.seq}-${i}`,
    kind: d.kind,
    label: d.label,
    url: d.url,
    addedBy: by,
    at: s.now,
    hash: mockHash(`${salt}|${d.kind}|${d.label}|${d.url ?? ''}`),
  }));
}

function settleMarket(s: AppState, marketId: string, outcome: Resolution): AppState {
  const m = s.markets[marketId];
  if (!m || m.settlement) return s;
  const stakes = m.predictions.map((p) => ({ seq: p.seq, member: p.memberId, side: p.side, amount: p.stake, placedAt: p.placedAt }));
  const res = settleWithCutoff(stakes, outcome, m.resolution?.eventTime ?? null);
  let next = s;
  for (const [member, amount] of Object.entries(res.payouts)) {
    const late = res.lateRefunds[member] ?? 0;
    const main = amount - late;
    const mainKind: LedgerKind = res.kind === 'WINNER' ? 'payout' : 'refund';
    next = post(next, m.communityId, member, main, mainKind, { type: 'market', id: m.id });
    next = post(next, m.communityId, member, late, 'refund', { type: 'market', id: m.id });
  }
  const resolution = m.resolution ? { ...m.resolution, finalOutcome: outcome, finalAt: s.now } : null;
  next = putMarket(next, {
    ...m,
    resolution,
    settlement: { kind: res.kind, reason: res.reason, outcome, payouts: res.payouts, lateRefunds: res.lateRefunds, scored: res.scored, at: s.now },
  });
  return appendLog(next, m.communityId, 'settlement', m.id, null);
}

function applyBook(s: AppState, ch: Challenge, book: ChallengeBook, kind: LedgerKind): AppState {
  let next = s;
  for (const who of [ch.terms.proposer, ch.terms.opponent]) {
    const delta = (book.released[who] ?? 0) - (ch.book.released[who] ?? 0);
    next = post(next, ch.communityId, who, delta, kind, { type: 'challenge', id: ch.id });
  }
  return putChallenge(next, { ...ch, book });
}

function settleChallenge(s: AppState, ch: Challenge, outcome: Resolution): AppState {
  const book = resolveChallenge(ch.terms, ch.book, outcome);
  const kind: LedgerKind = book.state === 'SETTLED' ? 'challenge_payout' : 'challenge_refund';
  let next = applyBook(s, ch, book, kind);
  const updated = next.challenges[ch.id];
  if (updated) next = putChallenge(next, { ...updated, settledAt: s.now });
  return appendLog(next, ch.communityId, book.state === 'SETTLED' ? 'challenge_settled' : 'challenge_voided', ch.id, null);
}

function validProbability(p: number | null): boolean {
  return p === null || (Number.isInteger(p) && p >= 1 && p <= 99);
}

// ----------------------------------------------------------------------------------------------- validate

export function validate(s: AppState, a: Action): ErrorCode | null {
  const actor = s.actingAs;
  switch (a.type) {
    case 'JOIN': {
      const c = s.communities[a.communityId];
      if (!c) return 'NOT_MEMBER';
      if (c.members.includes(actor)) return 'ALREADY_MEMBER';
      return null;
    }
    case 'PLACE': {
      const m = s.markets[a.marketId];
      if (!m) return 'NOT_OPEN';
      const c = s.communities[m.communityId];
      if (!c || !c.members.includes(actor)) return 'NOT_MEMBER';
      if (marketStatus(s, m) !== 'open') return 'CLOSED';
      if (actor === m.resolverId && !canResolverPredict(s, m)) return 'RESOLVER_CANNOT_PREDICT';
      const pos = positionOf(m, actor);
      if (pos && pos.side !== a.side) return 'OTHER_SIDE';
      if (!Number.isInteger(a.stake) || a.stake < Math.max(1, c.settings.minStake)) return 'BELOW_MIN';
      if ((pos?.stake ?? 0) + a.stake > c.settings.stakeCap) return 'OVER_CAP';
      if (balance(s, actor) < a.stake) return 'INSUFFICIENT';
      if (!pos && s.proto.probabilityMode === 'required' && a.probability === null) return 'PROBABILITY_REQUIRED';
      if (!validProbability(a.probability)) return 'BAD_PROBABILITY';
      return null;
    }
    case 'REVISE': {
      const m = s.markets[a.marketId];
      if (!m) return 'NOT_OPEN';
      if (marketStatus(s, m) !== 'open') return 'CLOSED';
      if (!positionOf(m, actor)) return 'NOT_PARTICIPANT';
      if (!validProbability(a.probability)) return 'BAD_PROBABILITY';
      return null;
    }
    case 'CREATE_MARKET': {
      const d = a.draft;
      const c = s.communities[d.communityId];
      if (!c || !c.members.includes(actor)) return 'NOT_MEMBER';
      if (!d.question.trim() || !d.criteria.trim()) return 'MISSING_FIELDS';
      if (d.id && s.markets[d.id]) return 'MISSING_FIELDS';
      if (!c.members.includes(d.resolverId)) return 'MISSING_FIELDS';
      if (d.closeAt <= s.now || d.resolveBy < d.closeAt) return 'BAD_DATES';
      if (d.visibility === 'hidden' && c.members.length < HIDDEN_MIN_MEMBERS) return 'HIDDEN_NEEDS_4';
      if (looksProhibited(`${d.question} ${d.criteria}`)) return 'PROHIBITED_TOPIC';
      return null;
    }
    case 'CLARIFY': {
      const m = s.markets[a.marketId];
      if (!m || !a.text.trim()) return 'MISSING_FIELDS';
      if (actor !== m.creatorId && actor !== m.resolverId) return 'NOT_ELIGIBLE';
      return null;
    }
    case 'COMMENT': {
      const m = s.markets[a.marketId];
      if (!m || !a.text.trim()) return 'MISSING_FIELDS';
      return isMember(s, m.communityId, actor) ? null : 'NOT_MEMBER';
    }
    case 'PROPOSE': {
      const m = s.markets[a.marketId];
      if (!m) return 'NOT_OPEN';
      const st = marketStatus(s, m);
      if (st === 'open') return 'NOT_YET_CLOSED';
      if (st !== 'closed') return 'NOT_OPEN';
      const c = s.communities[m.communityId];
      const adminFallback = s.now >= m.resolveBy + 72 * HOUR && (c?.admins.includes(actor) ?? false) && !positionOf(m, actor);
      if (actor !== m.resolverId && !adminFallback) return 'NOT_ELIGIBLE';
      if (a.evidence.length === 0 && !a.note.trim()) return 'EVIDENCE_REQUIRED';
      if (a.eventTime !== null && a.eventTime > s.now) return 'BAD_DATES';
      return null;
    }
    case 'ADD_EVIDENCE': {
      const m = s.markets[a.marketId];
      if (!m || !m.resolution || m.settlement) return 'NOT_OPEN';
      return isMember(s, m.communityId, actor) ? null : 'NOT_MEMBER';
    }
    case 'DISPUTE': {
      const m = s.markets[a.marketId];
      if (!m || !m.resolution || m.settlement) return 'NOT_OPEN';
      if (m.resolution.dispute) return 'ALREADY_DISPUTED';
      const end = disputeWindowEnd(s, m) ?? 0;
      if (s.now >= end) return 'WINDOW_OVER';
      if (!positionOf(m, actor) || actor === m.resolution.proposedBy) return 'NOT_PARTICIPANT';
      if (!a.reason.trim()) return 'MISSING_FIELDS';
      return null;
    }
    case 'DECIDE': {
      const d = s.markets[a.marketId]?.resolution?.dispute;
      if (!d || d.decision !== null) return 'NOT_OPEN';
      if (d.reviewer.kind === 'vote' || d.reviewer.memberId !== actor) return 'NOT_ELIGIBLE';
      return null;
    }
    case 'VOTE': {
      const d = s.markets[a.marketId]?.resolution?.dispute;
      if (!d || d.decision !== null || d.reviewer.kind !== 'vote') return 'NOT_OPEN';
      return d.reviewer.eligible.includes(actor) ? null : 'NOT_ELIGIBLE';
    }
    case 'FINALIZE_NOW': {
      const m = s.markets[a.marketId];
      if (!m || !m.resolution || m.resolution.dispute || m.settlement) return 'NOT_OPEN';
      return null;
    }
    case 'CANCEL_MARKET': {
      const m = s.markets[a.marketId];
      if (!m || m.settlement || m.cancellation) return 'NOT_OPEN';
      const c = s.communities[m.communityId];
      const isAdmin = c?.admins.includes(actor) ?? false;
      const neutralAdmin = isAdmin && !positionOf(m, actor);
      if (!neutralAdmin && actor !== m.resolverId) return 'NOT_ADMIN';
      if (!a.reason.trim()) return 'MISSING_FIELDS';
      return null;
    }
    case 'CREATE_CHALLENGE': {
      const d = a.draft;
      const c = s.communities[d.communityId];
      if (!c || !c.members.includes(actor) || !c.members.includes(d.opponentId)) return 'NOT_MEMBER';
      if (d.opponentId === actor) return 'SAME_PARTY';
      if (!d.claim.trim()) return 'MISSING_FIELDS';
      const err = validateTerms({ proposer: actor, opponent: d.opponentId, side: d.side, a: d.a, c: d.c });
      if (err === 'SAME_PARTY') return 'SAME_PARTY';
      if (err || d.a < c.settings.minStake || d.c < c.settings.minStake) return 'BELOW_MIN';
      if (d.a > c.settings.stakeCap || d.c > c.settings.stakeCap) return 'OVER_CAP';
      if (balance(s, actor) < d.a) return 'INSUFFICIENT';
      if (d.acceptDeadline <= s.now || d.closeAt < d.acceptDeadline) return 'BAD_DATES';
      if (d.arbiterId && (d.arbiterId === actor || d.arbiterId === d.opponentId)) return 'NOT_ELIGIBLE';
      if (looksProhibited(`${d.claim} ${d.criteria}`)) return 'PROHIBITED_TOPIC';
      if (!validProbability(d.probability)) return 'BAD_PROBABILITY';
      return null;
    }
    case 'ACCEPT_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch) return 'NOT_OPEN';
      if (ch.book.state !== 'OPEN') return 'NOT_OPEN';
      if (actor !== ch.terms.opponent) return 'NOT_OPPONENT';
      if (s.now >= ch.acceptDeadline) return 'EXPIRED';
      if (!Number.isInteger(a.amount) || a.amount < 1 || a.amount > ch.terms.c) return 'BAD_AMOUNT';
      if (Math.floor((ch.terms.a * a.amount) / ch.terms.c) < 1) return 'TOO_SMALL';
      if (balance(s, actor) < a.amount) return 'INSUFFICIENT';
      if (!validProbability(a.probability)) return 'BAD_PROBABILITY';
      return null;
    }
    case 'DECLINE_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch || ch.book.state !== 'OPEN') return 'NOT_OPEN';
      return actor === ch.terms.opponent ? null : 'NOT_OPPONENT';
    }
    case 'WITHDRAW_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch || ch.book.state !== 'OPEN') return 'NOT_OPEN';
      return actor === ch.terms.proposer ? null : 'NOT_ELIGIBLE';
    }
    case 'CANCEL_CONSENT': {
      const ch = s.challenges[a.challengeId];
      if (!ch || ch.book.state !== 'ACCEPTED') return 'NOT_OPEN';
      if (s.now >= ch.closeAt) return 'CLOSED';
      return actor === ch.terms.proposer || actor === ch.terms.opponent ? null : 'NOT_PARTICIPANT';
    }
    case 'PROPOSE_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch || challengeStatus(s, ch) !== 'awaiting_outcome') return s.now < (ch?.closeAt ?? 0) ? 'NOT_YET_CLOSED' : 'NOT_OPEN';
      if (actor !== ch.terms.proposer && actor !== ch.terms.opponent) return 'NOT_PARTICIPANT';
      if (a.evidence.length === 0) return 'EVIDENCE_REQUIRED';
      return null;
    }
    case 'RESPOND_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch || !ch.proposal || ch.proposal.response !== 'pending') return 'NOT_OPEN';
      const other = ch.proposal.by === ch.terms.proposer ? ch.terms.opponent : ch.terms.proposer;
      return actor === other ? null : 'NOT_ELIGIBLE';
    }
    case 'ARBITER_DECIDE': {
      const ch = s.challenges[a.challengeId];
      if (!ch || challengeStatus(s, ch) !== 'disagreed') return 'NOT_OPEN';
      return actor === ch.arbiterId ? null : 'NOT_ELIGIBLE';
    }
    case 'UPDATE_SETTINGS': {
      const c = s.communities[a.communityId];
      if (!c?.admins.includes(actor)) return 'NOT_ADMIN';
      const p = a.patch;
      if (p.stakeCap !== undefined && (!Number.isInteger(p.stakeCap) || p.stakeCap < 1)) return 'BAD_AMOUNT';
      if (p.disputeWindowHours !== undefined && (p.disputeWindowHours < 24 || p.disputeWindowHours > 72)) return 'BAD_AMOUNT';
      return null;
    }
    case 'DEPOSIT':
      if (!Number.isInteger(a.amount) || a.amount < MIN_DEPOSIT) return 'BELOW_MIN_DEPOSIT';
      return null;
    case 'WITHDRAW':
      if (!Number.isInteger(a.amount) || a.amount <= NETWORK_FEE) return 'BAD_AMOUNT';
      if (balance(s, actor) < a.amount) return 'INSUFFICIENT';
      return null;
    default:
      return null;
  }
}

// ----------------------------------------------------------------------------------------------- reduce

export function reduce(s0: AppState, a: Action): AppState {
  const actor = s0.actingAs;
  const s = { ...s0, seq: s0.seq + 1 };
  switch (a.type) {
    case 'ONBOARD': {
      const me = s.members[s.me];
      if (!me) return s;
      const name = a.name.trim() || me.name;
      const { nameRu, ...rest } = me;
      const kept = name === me.name && nameRu ? { ...rest, nameRu } : rest;
      return { ...s, onboarded: true, members: { ...s.members, [s.me]: { ...kept, name } } };
    }
    case 'JOIN': {
      const c = s.communities[a.communityId];
      if (!c) return s;
      let next: AppState = {
        ...s,
        communities: { ...s.communities, [c.id]: { ...c, members: [...c.members, actor], joinedAt: { ...c.joinedAt, [actor]: s.now } } },
        invitations: actor === s.me ? s.invitations.filter((id) => id !== c.id) : s.invitations,
      };
      // Joining never moves YAP; the first invitation join credits the one-time welcome grant (D35).
      if (!s.ledger.some((e) => e.memberId === actor && e.kind === 'welcome_grant')) {
        next = post(next, null, actor, WELCOME_GRANT, 'welcome_grant', { type: 'wallet', id: 'grant' });
      }
      return appendLog(next, c.id, 'member_joined', null, actor);
    }
    case 'PLACE': {
      const m = s.markets[a.marketId];
      if (!m) return s;
      const pos = positionOf(m, actor);
      let predictions: Prediction[];
      if (pos) {
        predictions = m.predictions.map((p) =>
          p.memberId === actor
            ? {
                ...p,
                stake: p.stake + a.stake,
                probability: a.probability ?? p.probability,
                history: [...p.history, { at: s.now, probability: a.probability ?? p.probability, addedStake: a.stake }],
              }
            : p,
        );
      } else {
        const seqNo = m.predictions.length;
        predictions = [
          ...m.predictions,
          {
            seq: seqNo, memberId: actor, side: a.side, stake: a.stake, probability: a.probability, placedAt: s.now,
            reason: a.reason.trim(), history: [{ at: s.now, probability: a.probability, addedStake: a.stake }],
          },
        ];
      }
      let next = putMarket(s, { ...m, predictions });
      next = post(next, m.communityId, actor, -a.stake, pos ? 'stake_add' : 'stake', { type: 'market', id: m.id });
      next = appendLog(next, m.communityId, 'prediction', m.id, actor);
      return addReceipt(next, m.id, actor, pos ? 'added' : 'placed');
    }
    case 'REVISE': {
      const m = s.markets[a.marketId];
      if (!m) return s;
      const predictions = m.predictions.map((p) =>
        p.memberId === actor ? { ...p, probability: a.probability, history: [...p.history, { at: s.now, probability: a.probability, addedStake: 0 }] } : p,
      );
      let next = putMarket(s, { ...m, predictions });
      next = appendLog(next, m.communityId, 'forecast_revised', m.id, actor);
      return addReceipt(next, m.id, actor, 'revised');
    }
    case 'CREATE_MARKET': {
      const d = a.draft;
      const id = d.id ?? `m${s.seq}`;
      const m: Market = {
        id, communityId: d.communityId, question: d.question.trim(), criteria: d.criteria.trim(), source: d.source.trim(),
        ambiguity: d.ambiguity, creatorId: actor, resolverId: d.resolverId, reviewerId: d.reviewerId, subjectId: d.subjectId,
        createdAt: s.now, closeAt: d.closeAt, resolveBy: d.resolveBy, visibility: d.visibility, predictions: [], comments: [],
        clarifications: [], resolution: null, settlement: null, cancellation: null,
        rulesHash: mockHash(`rules|${id}|${d.question}|${d.criteria}|${d.source}|${d.closeAt}|${d.resolverId}|${d.visibility}`),
      };
      return appendLog(putMarket(s, m), d.communityId, 'market_published', id, actor);
    }
    case 'CLARIFY': {
      const m = s.markets[a.marketId];
      if (!m) return s;
      const next = putMarket(s, { ...m, clarifications: [...m.clarifications, { at: s.now, text: a.text.trim() }] });
      return appendLog(next, m.communityId, 'clarification', m.id, actor);
    }
    case 'COMMENT': {
      const m = s.markets[a.marketId];
      if (!m) return s;
      return putMarket(s, { ...m, comments: [...m.comments, { id: `C${s.seq}`, memberId: actor, at: s.now, text: a.text.trim() }] });
    }
    case 'PROPOSE': {
      const m = s.markets[a.marketId];
      if (!m) return s;
      const evidence = evidenceFrom(s, a.evidence, actor, m.id);
      const next = putMarket(s, {
        ...m,
        resolution: {
          proposedBy: actor, proposedAt: s.now, outcome: a.outcome, evidence, eventTime: a.eventTime, note: a.note.trim(),
          dispute: null, finalOutcome: null, finalAt: null,
        },
      });
      return appendLog(next, m.communityId, 'resolution_proposed', m.id, actor);
    }
    case 'ADD_EVIDENCE': {
      const m = s.markets[a.marketId];
      if (!m?.resolution) return s;
      const ev = evidenceFrom(s, [a.evidence], actor, m.id);
      const next = putMarket(s, { ...m, resolution: { ...m.resolution, evidence: [...m.resolution.evidence, ...ev] } });
      return appendLog(next, m.communityId, 'evidence_added', m.id, actor);
    }
    case 'DISPUTE': {
      const m = s.markets[a.marketId];
      if (!m?.resolution) return s;
      const reviewer = chooseReviewer(s, m);
      const dispute: Dispute = { by: actor, at: s.now, reason: a.reason.trim(), reviewer, votes: {}, decision: null, decidedAt: null };
      let next = putMarket(s, { ...m, resolution: { ...m.resolution, dispute } });
      next = appendLog(next, m.communityId, 'dispute_opened', m.id, actor);
      if (reviewer.kind === 'none') return decideDispute(next, m.id, 'INVALID');
      return next;
    }
    case 'DECIDE':
      return decideDispute(s, a.marketId, a.decision);
    case 'VOTE': {
      const m = s.markets[a.marketId];
      const d = m?.resolution?.dispute;
      if (!m?.resolution || !d) return s;
      const votes = { ...d.votes, [actor]: a.vote };
      const next = putMarket(s, { ...m, resolution: { ...m.resolution, dispute: { ...d, votes } } });
      return Object.keys(votes).length === d.reviewer.eligible.length ? tallyVote(next, m.id) : next;
    }
    case 'FINALIZE_NOW': {
      // Prototype shortcut: jump the clock to the end of the dispute window.
      const m = s.markets[a.marketId];
      const end = m ? disputeWindowEnd(s, m) : null;
      return end === null ? s : advance(s, Math.max(0, end - s.now));
    }
    case 'CANCEL_MARKET': {
      const m = s.markets[a.marketId];
      if (!m) return s;
      let next = putMarket(s, { ...m, cancellation: { by: actor, at: s.now, reason: a.reason.trim() } });
      next = appendLog(next, m.communityId, 'market_cancelled', m.id, actor);
      return settleMarket(next, m.id, 'CANCELLED');
    }
    case 'CREATE_CHALLENGE': {
      const d = a.draft;
      const id = d.id ?? `ch${s.seq}`;
      const ch: Challenge = {
        id, communityId: d.communityId, claim: d.claim.trim(), criteria: d.criteria.trim(),
        terms: { proposer: actor, opponent: d.opponentId, side: d.side, a: d.a, c: d.c },
        proposerProbability: d.probability, opponentProbability: null, createdAt: s.now, acceptDeadline: d.acceptDeadline,
        closeAt: d.closeAt, arbiterId: d.arbiterId, book: newBook(), proposal: null, arbiterDecision: null, settledAt: null,
      };
      let next = putChallenge(s, ch);
      next = post(next, d.communityId, actor, -d.a, 'challenge_stake', { type: 'challenge', id });
      return appendLog(next, d.communityId, 'challenge_created', id, actor);
    }
    case 'ACCEPT_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch) return s;
      const book = acceptChallenge(ch.terms, ch.book, actor, a.amount, s.now, ch.acceptDeadline);
      if (typeof book === 'string') return s;
      let next = post(s, ch.communityId, actor, -a.amount, 'challenge_stake', { type: 'challenge', id: ch.id });
      next = applyBook(next, { ...ch, opponentProbability: a.probability }, book, 'challenge_release');
      return appendLog(next, ch.communityId, 'challenge_accepted', ch.id, actor);
    }
    case 'DECLINE_CHALLENGE':
    case 'WITHDRAW_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch) return s;
      const book = voidOpen(ch.terms, ch.book, a.type === 'DECLINE_CHALLENGE' ? 'DECLINED' : 'WITHDRAWN');
      return appendLog(applyBook(s, ch, book, 'challenge_refund'), ch.communityId, 'challenge_voided', ch.id, actor);
    }
    case 'CANCEL_CONSENT': {
      const ch = s.challenges[a.challengeId];
      if (!ch) return s;
      const book = consentToCancel(ch.terms, ch.book, actor);
      const next = applyBook(s, ch, book, 'challenge_refund');
      return book.state === 'VOID_MUTUAL' ? appendLog(next, ch.communityId, 'challenge_voided', ch.id, actor) : next;
    }
    case 'PROPOSE_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch) return s;
      const evidence = evidenceFrom(s, a.evidence, actor, ch.id);
      return putChallenge(s, { ...ch, proposal: { by: actor, at: s.now, outcome: a.outcome, evidence, response: 'pending', respondedAt: null } });
    }
    case 'RESPOND_CHALLENGE': {
      const ch = s.challenges[a.challengeId];
      if (!ch?.proposal) return s;
      const updated = { ...ch, proposal: { ...ch.proposal, response: a.response, respondedAt: s.now } };
      const next = putChallenge(s, updated);
      if (a.response === 'confirmed') return settleChallenge(next, updated, ch.proposal.outcome);
      // Disagreement without an agreed arbiter: the safe fallback is an event void (refunds, nothing scored).
      return ch.arbiterId ? next : settleChallenge(next, updated, 'INVALID');
    }
    case 'ARBITER_DECIDE': {
      const ch = s.challenges[a.challengeId];
      if (!ch) return s;
      const updated = { ...ch, arbiterDecision: a.decision };
      return settleChallenge(putChallenge(s, updated), updated, a.decision);
    }
    case 'UPDATE_SETTINGS': {
      const c = s.communities[a.communityId];
      if (!c) return s;
      return { ...s, communities: { ...s.communities, [c.id]: { ...c, settings: { ...c.settings, ...a.patch } } } };
    }
    case 'TICK':
      return advance(s, a.ms);
    case 'ACT_AS':
      return { ...s, actingAs: a.memberId };
    case 'PROTO':
      return { ...s, proto: { ...s.proto, ...a.patch } };
    case 'DEPOSIT': {
      const label = `dep|${actor}|${s.seq}|${s.now}`;
      const height = s.wallet.height + 1;
      const chain: ChainInfo = { ...demoTxIds(label), address: memberAddress(s, actor), fee: NETWORK_FEE, status: 'final', height };
      const next = { ...s, wallet: { ...s.wallet, height, addressVerified: actor === s.me ? true : s.wallet.addressVerified } };
      return post(next, null, actor, a.amount, 'deposit', { type: 'wallet', id: `D${s.seq}` }, chain);
    }
    case 'WITHDRAW': {
      const label = `wd|${actor}|${s.seq}|${s.now}`;
      const chain: ChainInfo = { ...demoTxIds(label), address: memberAddress(s, actor), fee: NETWORK_FEE, status: 'sent', height: null };
      return post(s, null, actor, -a.amount, 'withdrawal', { type: 'wallet', id: `W${s.seq}` }, chain);
    }
  }
}

function addReceipt(s: AppState, marketId: string, memberId: MemberId, action: 'placed' | 'added' | 'revised'): AppState {
  const m = s.markets[marketId];
  const p = m ? positionOf(m, memberId) : undefined;
  const entry = [...s.log].reverse().find((e) => e.communityId === m?.communityId);
  if (!m || !p || !entry) return s;
  return {
    ...s,
    receipts: [
      ...s.receipts,
      {
        id: `R${s.receipts.length + 1}`, communityId: m.communityId, marketId, memberId, action, side: p.side, stake: p.stake,
        probability: p.probability, at: s.now, logIndex: entry.index, entryHash: entry.hash, headHash: entry.hash,
        rulesHash: m.rulesHash, pseudonym: m.visibility === 'hidden' ? `P${p.seq + 1}` : pseudonym(m.communityId, memberId),
      },
    ],
  };
}

function decideDispute(s: AppState, marketId: string, decision: Resolution): AppState {
  const m = s.markets[marketId];
  const d = m?.resolution?.dispute;
  if (!m?.resolution || !d) return s;
  let next = putMarket(s, { ...m, resolution: { ...m.resolution, dispute: { ...d, decision, decidedAt: s.now } } });
  next = appendLog(next, m.communityId, 'dispute_decided', m.id, d.reviewer.memberId);
  return settleMarket(next, m.id, decision);
}

export function tallyVote(s: AppState, marketId: string): AppState {
  const d = s.markets[marketId]?.resolution?.dispute;
  if (!d) return s;
  const counts = new Map<Resolution, number>();
  for (const v of Object.values(d.votes)) counts.set(v, (counts.get(v) ?? 0) + 1);
  const sorted = [...counts.entries()].sort((x, y) => y[1] - x[1]);
  const top = sorted[0];
  const tie = sorted.length > 1 && sorted[1]?.[1] === top?.[1];
  return decideDispute(s, marketId, !top || tie ? 'INVALID' : top[0]);
}

/** Moves the prototype clock and applies every deadline that passed (dispute windows, expiries, votes). */
export function advance(s0: AppState, ms: number): AppState {
  const before = s0.now;
  let s: AppState = { ...s0, now: s0.now + ms };
  // simulated network: one mock block per 5 minutes of prototype time; sent withdrawals become final
  const height = s0.wallet.height + Math.floor(ms / (5 * 60_000));
  if (s.ledger.some((e) => e.chain?.status === 'sent' && s.now - e.at >= SIMULATED_FINALITY_MS)) {
    s = {
      ...s,
      ledger: s.ledger.map((e) =>
        e.chain?.status === 'sent' && s.now - e.at >= SIMULATED_FINALITY_MS
          ? { ...e, chain: { ...e.chain, status: 'final' as const, height: s0.wallet.height + 1 } }
          : e,
      ),
    };
  }
  s = { ...s, wallet: { ...s.wallet, height: Math.max(height, s0.wallet.height + 1) } };
  for (const m of Object.values(s.markets)) {
    if (!m.cancellation && !m.resolution && before < m.closeAt && m.closeAt <= s.now) {
      s = appendLog({ ...s, now: m.closeAt }, m.communityId, 'market_closed', m.id, null);
      s = { ...s, now: s0.now + ms };
    }
  }
  for (const id of Object.keys(s.markets)) {
    const m = s.markets[id];
    if (!m?.resolution || m.settlement || m.cancellation) continue;
    const d = m.resolution.dispute;
    if (!d) {
      const end = disputeWindowEnd(s, m) ?? Infinity;
      if (s.now >= end) s = settleMarket(s, id, m.resolution.outcome);
    } else if (d.decision === null && d.reviewer.kind === 'vote' && s.now >= d.at + VOTE_WINDOW) {
      s = tallyVote(s, id);
    }
  }
  for (const id of Object.keys(s.challenges)) {
    const ch = s.challenges[id];
    if (!ch) continue;
    if (ch.book.state === 'OPEN' && s.now >= ch.acceptDeadline) {
      const book = voidOpen(ch.terms, ch.book, 'EXPIRED');
      s = appendLog(applyBook(s, ch, book, 'challenge_refund'), ch.communityId, 'challenge_voided', ch.id, null);
    } else if (ch.proposal?.response === 'pending' && s.now >= ch.proposal.at + CHALLENGE_RESPONSE_WINDOW) {
      // Silence counts as confirmation after the window (resolution-and-disputes §4).
      const updated = { ...ch, proposal: { ...ch.proposal, response: 'confirmed' as const, respondedAt: s.now } };
      s = settleChallenge(putChallenge(s, updated), updated, ch.proposal.outcome);
    }
  }
  return s;
}

export function textOf(t: Text): string {
  return typeof t === 'string' ? t : t.en;
}

export const DAY_MS = DAY;
