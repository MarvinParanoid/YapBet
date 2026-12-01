/**
 * Binary pari-mutuel settlement — a TypeScript port of the accepted M0.2 reference
 * (research/economics/yapbet_sim/mechanisms/parimutuel.py) with the approved defaults:
 * zero rake, largest-remainder residual, refund when nobody is on one side.
 *
 * Prototype only. Amounts are integer points. Fixture tests compare this port with the Python reference.
 */

export type Side = 'yes' | 'no';
export type EventVoidReason = 'CANCELLED' | 'INVALID';
export type Resolution = Side | EventVoidReason;

export interface PoolStake {
  /** Global acceptance order inside the market (first stake gets the lowest seq). */
  seq: number;
  member: string;
  side: Side;
  amount: number;
}

export type SettlementKind =
  /** Valid outcome with stakes on both sides: winners share the pool. Forecasts scored. */
  | 'WINNER'
  /** Valid outcome but one side was empty: every stake refunded. Forecasts still scored (M0.2). */
  | 'ONE_SIDED_REFUND'
  /** No stakes at all. Forecasts (if any) still scored. */
  | 'NO_STAKES'
  /** CANCELLED or INVALID event: every stake refunded, no forecasts scored. */
  | 'EVENT_VOID';

export interface PoolSettlement {
  kind: SettlementKind;
  /** Reason code mirroring the Python reference (WINNER, NO_WINNING_STAKE, NO_LOSING_STAKE, CANCELLED, …). */
  reason: string;
  /** Points returned to each member, including their own stake back. */
  payouts: Record<string, number>;
  total: number;
  /** True when forecasts on this market count for the forecasting board. */
  scored: boolean;
}

export function pools(stakes: readonly PoolStake[]): { yes: number; no: number; total: number } {
  let yes = 0;
  let no = 0;
  for (const s of stakes) {
    if (s.side === 'yes') yes += s.amount;
    else no += s.amount;
  }
  return { yes, no, total: yes + no };
}

/** Share of the pool on a side, 0..1, or null when the pool is empty. A pool share is not a probability. */
export function poolShare(stakes: readonly PoolStake[], side: Side): number | null {
  const p = pools(stakes);
  if (p.total === 0) return null;
  return (side === 'yes' ? p.yes : p.no) / p.total;
}

/**
 * Gross points returned per point staked if `side` wins and `extra` more is staked on it now.
 * Display only: the final multiplier depends on every stake placed until close.
 */
export function indicativeMultiplier(stakes: readonly PoolStake[], side: Side, extra = 0): number | null {
  const p = pools(stakes);
  const w = (side === 'yes' ? p.yes : p.no) + extra;
  if (w === 0) return null;
  return (p.total + extra) / w;
}

function refundAll(stakes: readonly PoolStake[], kind: SettlementKind, reason: string, scored: boolean): PoolSettlement {
  const payouts: Record<string, number> = {};
  for (const s of stakes) payouts[s.member] = (payouts[s.member] ?? 0) + s.amount;
  return { kind, reason, payouts, total: pools(stakes).total, scored };
}

export function settlePool(stakes: readonly PoolStake[], resolution: Resolution): PoolSettlement {
  const { total } = pools(stakes);
  if (resolution === 'CANCELLED' || resolution === 'INVALID') {
    return refundAll(stakes, 'EVENT_VOID', resolution, false);
  }
  if (total === 0) return { kind: 'NO_STAKES', reason: 'NO_STAKES', payouts: {}, total: 0, scored: true };

  const winPool = pools(stakes)[resolution];
  if (winPool === 0) return refundAll(stakes, 'ONE_SIDED_REFUND', 'NO_WINNING_STAKE', true);
  if (total - winPool === 0) return refundAll(stakes, 'ONE_SIDED_REFUND', 'NO_LOSING_STAKE', true);

  const dist = total; // zero rake (approved baseline)
  const agg = new Map<string, number>();
  const firstSeq = new Map<string, number>();
  for (const s of [...stakes].sort((a, b) => a.seq - b.seq)) {
    if (s.side !== resolution) continue;
    agg.set(s.member, (agg.get(s.member) ?? 0) + s.amount);
    if (!firstSeq.has(s.member)) firstSeq.set(s.member, s.seq);
  }
  const payouts: Record<string, number> = {};
  const rems: { rem: number; seq: number; member: string }[] = [];
  for (const [member, st] of agg) {
    const q = Math.floor((dist * st) / winPool);
    payouts[member] = q;
    rems.push({ rem: (dist * st) % winPool, seq: firstSeq.get(member) ?? 0, member });
  }
  const residual = dist - Object.values(payouts).reduce((a, b) => a + b, 0);
  if (residual < 0 || residual >= Math.max(1, agg.size)) throw new Error('residual out of range');
  rems.sort((a, b) => b.rem - a.rem || a.seq - b.seq || (a.member < b.member ? -1 : a.member > b.member ? 1 : 0));
  for (const r of rems.slice(0, residual)) payouts[r.member] = (payouts[r.member] ?? 0) + 1;

  const paid = Object.values(payouts).reduce((a, b) => a + b, 0);
  if (paid !== total) throw new Error('conservation violated');
  return { kind: 'WINNER', reason: 'WINNER', payouts, total, scored: true };
}

/**
 * Event-time cutoff (verifiable markets §3.1): predictions accepted at or after the recorded event time are
 * refunded and not scored; the rest settle normally. Returns the settlement of the eligible set plus refunds.
 */
export function settleWithCutoff(
  stakes: readonly (PoolStake & { placedAt: number })[],
  resolution: Resolution,
  eventTime: number | null,
): PoolSettlement & { lateRefunds: Record<string, number> } {
  if (eventTime === null || resolution === 'CANCELLED' || resolution === 'INVALID') {
    return { ...settlePool(stakes, resolution), lateRefunds: {} };
  }
  const eligible = stakes.filter((s) => s.placedAt < eventTime);
  const late = stakes.filter((s) => s.placedAt >= eventTime);
  const base = settlePool(eligible, resolution);
  const lateRefunds: Record<string, number> = {};
  for (const s of late) lateRefunds[s.member] = (lateRefunds[s.member] ?? 0) + s.amount;
  const payouts = { ...base.payouts };
  for (const [m, v] of Object.entries(lateRefunds)) payouts[m] = (payouts[m] ?? 0) + v;
  return { ...base, payouts, total: pools(stakes).total, lateRefunds };
}
