import { brier, boardStatus, brierTier, type BoardStatus } from '../domain/scoring';
import { pools } from '../domain/pool';
import { challengeStatus, HIDDEN_MIN_PREDICTORS, hiddenBatchCutoff, marketStatus, positionOf } from './logic';
import type { AppState, Challenge, Market, MemberId } from './types';
import { SEASON_START, sum } from './util';

export interface ForecastRow {
  memberId: MemberId;
  n: number;
  meanBrier: number | null;
  /** Mean over questions of (others' mean Brier − own Brier); positive = better than the group. Optional display. */
  vsGroup: number | null;
  status: BoardStatus;
  tier: ReturnType<typeof brierTier> | null;
}

/** Scored forecasts: valid outcome, settled in the season, last probability before close (P-5). */
export function scoredForecasts(s: AppState, communityId: string): { memberId: MemberId; brier: number; marketId: string }[] {
  const out: { memberId: MemberId; brier: number; marketId: string }[] = [];
  for (const m of Object.values(s.markets)) {
    if (m.communityId !== communityId || !m.settlement?.scored || m.settlement.at < SEASON_START) continue;
    const outcome = m.settlement.outcome;
    if (outcome !== 'yes' && outcome !== 'no') continue;
    const late = m.settlement.lateRefunds;
    for (const p of m.predictions) {
      if (p.probability === null || late[p.memberId]) continue;
      const last = [...p.history].reverse().find((h) => h.at < m.closeAt && h.probability !== null)?.probability ?? p.probability;
      out.push({ memberId: p.memberId, brier: brier(last, outcome), marketId: m.id });
    }
  }
  return out;
}

export function forecastBoard(s: AppState, communityId: string): ForecastRow[] {
  const c = s.communities[communityId];
  if (!c) return [];
  const all = scoredForecasts(s, communityId);
  const byMarket = new Map<string, { memberId: MemberId; brier: number }[]>();
  for (const f of all) byMarket.set(f.marketId, [...(byMarket.get(f.marketId) ?? []), f]);
  const rows = c.members.map((id): ForecastRow => {
    const mine = all.filter((f) => f.memberId === id);
    const n = mine.length;
    const meanBrier = n ? sum(mine.map((f) => f.brier)) / n : null;
    const rel: number[] = [];
    for (const f of mine) {
      const others = (byMarket.get(f.marketId) ?? []).filter((o) => o.memberId !== id);
      if (others.length >= 2) rel.push(sum(others.map((o) => o.brier)) / others.length - f.brier);
    }
    return {
      memberId: id, n, meanBrier, vsGroup: rel.length ? sum(rel) / rel.length : null, status: boardStatus(n),
      tier: meanBrier === null ? null : brierTier(meanBrier),
    };
  });
  // D34 (M0.4.1): everyone with >= 10 scored forecasts is ordered by Brier, provisional members included
  // (they keep their "provisional" label); members below 10 follow, unranked.
  const eligible = (r: ForecastRow): number => (r.status === 'unranked' ? 1 : 0);
  return rows.sort((a, b) => eligible(a) - eligible(b) || (a.meanBrier ?? 9) - (b.meanBrier ?? 9) || b.n - a.n);
}

export interface EconomicRow {
  memberId: MemberId;
  net: number;
  staked: number;
  settledCount: number;
}

/** Net YAP (yip) gained or lost on settled markets and challenges in the season. Not a measure of skill. */
export function economicBoard(s: AppState, communityId: string): EconomicRow[] {
  const c = s.communities[communityId];
  if (!c) return [];
  const rows = c.members.map((id): EconomicRow => {
    let net = 0;
    let staked = 0;
    let settledCount = 0;
    for (const m of Object.values(s.markets)) {
      if (m.communityId !== communityId || !m.settlement || m.settlement.at < SEASON_START) continue;
      const p = positionOf(m, id);
      if (!p) continue;
      settledCount++;
      staked += p.stake;
      net += (m.settlement.payouts[id] ?? 0) - p.stake;
    }
    for (const ch of Object.values(s.challenges)) {
      if (ch.communityId !== communityId || ch.settledAt === null) continue;
      if (ch.terms.proposer !== id && ch.terms.opponent !== id) continue;
      const put = ch.terms.proposer === id ? ch.terms.a : ch.book.filled;
      settledCount++;
      staked += put;
      net += (ch.book.released[id] ?? 0) - put;
    }
    return { memberId: id, net, staked, settledCount };
  });
  return rows.sort((a, b) => b.net - a.net || a.memberId.localeCompare(b.memberId));
}

export interface HiddenAggregates {
  shown: boolean;
  predictors: number;
  countLabel: string;
  yesSharePct: number | null;
  communityProbability: number | null;
  asOf: number;
}

function coarseCount(n: number): string {
  if (n < 3) return '<3';
  if (n <= 4) return '3–4';
  if (n <= 9) return '5–9';
  return '10+';
}

/** Interface-level aggregates for Hidden Identity markets (privacy model §2.1): ≥ 3 predictors, 5 % rounding, 30-min batches. */
export function hiddenAggregates(s: AppState, m: Market): HiddenAggregates {
  const cutoff = hiddenBatchCutoff(s, m);
  const visible = m.predictions.filter((p) => p.placedAt < cutoff);
  const n = visible.length;
  const shown = n >= HIDDEN_MIN_PREDICTORS;
  const st = pools(visible.map((p) => ({ seq: p.seq, member: p.memberId, side: p.side, amount: p.stake })));
  const probs = visible.map((p) => p.probability).filter((p): p is number => p !== null);
  const round5 = (x: number): number => Math.round(x / 5) * 5;
  return {
    shown,
    predictors: n,
    countLabel: coarseCount(n),
    yesSharePct: shown && st.total ? round5((100 * st.yes) / st.total) : null,
    communityProbability: shown && probs.length ? round5(sum(probs) / probs.length) : null,
    asOf: cutoff,
  };
}

export function communityProbability(m: Market): number | null {
  const probs = m.predictions.map((p) => p.probability).filter((p): p is number => p !== null);
  return probs.length ? Math.round(sum(probs) / probs.length) : null;
}

export type TaskKind = 'accept_challenge' | 'resolve_market' | 'decide_dispute' | 'vote' | 'respond_challenge' | 'propose_challenge' | 'arbitrate';

export interface Task {
  kind: TaskKind;
  communityId: string;
  refId: string;
  due: number | null;
}

/** "Waiting for you" items for a member, across or within communities. */
export function tasksFor(s: AppState, memberId: MemberId, communityId?: string): Task[] {
  const tasks: Task[] = [];
  for (const m of Object.values(s.markets)) {
    if (m.archived || (communityId && m.communityId !== communityId)) continue;
    const st = marketStatus(s, m);
    if (st === 'closed' && m.resolverId === memberId) tasks.push({ kind: 'resolve_market', communityId: m.communityId, refId: m.id, due: m.resolveBy });
    const d = m.resolution?.dispute;
    if (st === 'disputed' && d) {
      if (d.reviewer.kind !== 'vote' && d.reviewer.memberId === memberId) tasks.push({ kind: 'decide_dispute', communityId: m.communityId, refId: m.id, due: null });
      if (d.reviewer.kind === 'vote' && d.reviewer.eligible.includes(memberId) && !d.votes[memberId]) tasks.push({ kind: 'vote', communityId: m.communityId, refId: m.id, due: d.at });
    }
  }
  for (const ch of Object.values(s.challenges)) {
    if (communityId && ch.communityId !== communityId) continue;
    const st = challengeStatus(s, ch);
    if (st === 'open' && ch.terms.opponent === memberId) tasks.push({ kind: 'accept_challenge', communityId: ch.communityId, refId: ch.id, due: ch.acceptDeadline });
    const party = ch.terms.proposer === memberId || ch.terms.opponent === memberId;
    if (st === 'awaiting_outcome' && party) tasks.push({ kind: 'propose_challenge', communityId: ch.communityId, refId: ch.id, due: null });
    if (st === 'awaiting_response' && party && ch.proposal?.by !== memberId) tasks.push({ kind: 'respond_challenge', communityId: ch.communityId, refId: ch.id, due: null });
    if (st === 'disagreed' && ch.arbiterId === memberId) tasks.push({ kind: 'arbitrate', communityId: ch.communityId, refId: ch.id, due: null });
  }
  return tasks;
}

export function myChallenges(s: AppState, memberId: MemberId): Challenge[] {
  return Object.values(s.challenges)
    .filter((c) => c.terms.proposer === memberId || c.terms.opponent === memberId)
    .sort((a, b) => b.createdAt - a.createdAt);
}

export function myMarkets(s: AppState, memberId: MemberId): Market[] {
  return Object.values(s.markets)
    .filter((m) => !m.archived && (positionOf(m, memberId) || m.creatorId === memberId || m.resolverId === memberId))
    .sort((a, b) => b.createdAt - a.createdAt);
}

// --------------------------------------------------------------------------------------- people and activity

/** Members whose participation may be shown for a market: none for Hidden Identity markets. */
export function visibleParticipants(m: Market): MemberId[] {
  if (m.visibility === 'hidden') return [];
  return m.predictions.map((p) => p.memberId);
}

export type ActivityKind =
  | 'joined' | 'market_created' | 'predicted' | 'commented' | 'proposed' | 'disputed' | 'settled' | 'cancelled'
  | 'challenge_offered' | 'challenge_accepted' | 'challenge_settled';

export interface ActivityItem {
  kind: ActivityKind;
  at: number;
  memberId: MemberId | null;
  ref: { type: 'market' | 'challenge' | 'community'; id: string };
  side?: 'yes' | 'no';
}

/**
 * Recent community activity built from the fictional state. Hidden Identity markets never contribute
 * predictions or comments (not even anonymously, to avoid timing inference); only their publication and outcome.
 */
export function recentActivity(s: AppState, communityId: string, limit = 8): ActivityItem[] {
  const out: ActivityItem[] = [];
  const c = s.communities[communityId];
  for (const [memberId, at] of Object.entries(c?.joinedAt ?? {})) {
    out.push({ kind: 'joined', at, memberId, ref: { type: 'community', id: communityId } });
  }
  for (const m of Object.values(s.markets)) {
    if (m.communityId !== communityId || m.archived) continue;
    const ref = { type: 'market' as const, id: m.id };
    out.push({ kind: 'market_created', at: m.createdAt, memberId: m.creatorId, ref });
    if (m.visibility === 'open') {
      for (const p of m.predictions) out.push({ kind: 'predicted', at: p.placedAt, memberId: p.memberId, ref, side: p.side });
      for (const c of m.comments) out.push({ kind: 'commented', at: c.at, memberId: c.memberId, ref });
    }
    if (m.resolution) out.push({ kind: 'proposed', at: m.resolution.proposedAt, memberId: m.resolution.proposedBy, ref });
    if (m.resolution?.dispute && m.visibility === 'open') out.push({ kind: 'disputed', at: m.resolution.dispute.at, memberId: m.resolution.dispute.by, ref });
    if (m.cancellation) out.push({ kind: 'cancelled', at: m.cancellation.at, memberId: m.cancellation.by, ref });
    else if (m.settlement) out.push({ kind: 'settled', at: m.settlement.at, memberId: null, ref });
  }
  for (const ch of Object.values(s.challenges)) {
    if (ch.communityId !== communityId) continue;
    const ref = { type: 'challenge' as const, id: ch.id };
    out.push({ kind: 'challenge_offered', at: ch.createdAt, memberId: ch.terms.proposer, ref });
    if (ch.book.filled > 0) {
      const acceptedAt = s.log.find((e) => e.ref === ch.id && e.type === 'challenge_accepted')?.at ?? ch.createdAt;
      out.push({ kind: 'challenge_accepted', at: acceptedAt, memberId: ch.terms.opponent, ref });
    }
    if (ch.settledAt !== null) out.push({ kind: 'challenge_settled', at: ch.settledAt, memberId: null, ref });
  }
  return out.filter((x) => x.at <= s.now).sort((a, b) => b.at - a.at).slice(0, limit);
}

export interface CommunityStats {
  settledMarkets: number;
  predictions: number;
  /** yip staked in markets that are not settled or cancelled */
  openPool: number;
}

/** Season figures for the community header (computed from the same state as everything else). */
export function communityStats(s: AppState, communityId: string): CommunityStats {
  let settledMarkets = 0;
  let predictions = 0;
  let openPool = 0;
  for (const m of Object.values(s.markets)) {
    if (m.communityId !== communityId) continue;
    predictions += m.predictions.length;
    if (m.settlement && !m.cancellation) settledMarkets++;
    if (!m.settlement && !m.cancellation) openPool += sum(m.predictions.map((p) => p.stake));
  }
  return { settledMarkets, predictions, openPool };
}
