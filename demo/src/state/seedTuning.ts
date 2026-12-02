/**
 * Seed-only helper: keeps the demo member's history in whole cents. A pari-mutuel payout is usually fractional
 * (largest-remainder split in yip), which made the member's wallet history end with an odd top-up such as
 * 127.450752 YAP. Before a seeded market is replayed, we pre-compute its settlement with the real rules and pick a
 * stake for that member whose payout is a whole number of cents. The rules themselves are untouched.
 */
import { settlePool, type Side } from '../domain/pool';

export interface SeedBet {
  member: string;
  side: Side;
  amount: number;
}

const CENT = 10_000; // yip

export function payoutFor(bets: readonly SeedBet[], outcome: Side, member: string): number {
  const res = settlePool(bets.map((b, seq) => ({ seq, member: b.member, side: b.side, amount: b.amount })), outcome);
  return res.payouts[member] ?? 0;
}

/**
 * Returns the bets with `member`'s stake replaced by the first option (current amount first) that yields a
 * cent-exact payout, or null when no option does (the caller then gives the slot to someone else).
 */
export function centExact(bets: readonly SeedBet[], outcome: Side, member: string, options: readonly number[]): SeedBet[] | null {
  const i = bets.findIndex((b) => b.member === member);
  if (i < 0) return [...bets];
  const current = bets[i]?.amount ?? 0;
  for (const amount of [current, ...options.filter((o) => o !== current)]) {
    const next = bets.map((b, j) => (j === i ? { ...b, amount } : b));
    if (payoutFor(next, outcome, member) % CENT === 0) return next;
  }
  return null;
}
