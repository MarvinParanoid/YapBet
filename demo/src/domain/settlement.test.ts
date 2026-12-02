import { describe, expect, it } from 'vitest';
import fixtures from './fixtures/m02-reference.json';
import { indicativeMultiplier, poolShare, settlePool, settleWithCutoff, type PoolStake, type Resolution } from './pool';
import { accept, atRiskFor, newBook, resolveChallenge, voidOpen, type ChallengeTerms } from './challenge';
import { boardStatus, brier } from './scoring';

interface PoolCase {
  stakes: PoolStake[];
  resolution: Resolution;
  status: string;
  reason: string;
  payouts: Record<string, number>;
  outcome_valid: boolean;
}
interface ChallengeCase {
  a: number;
  c: number;
  side: 'yes' | 'no';
  action: 'accept' | 'decline' | 'withdraw' | 'expire';
  amount: number | null;
  accept_result: string | null;
  resolution: Resolution;
  state: string;
  at_risk: number;
  final: Record<string, number>;
}

describe('pool settlement matches the M0.2 Python reference', () => {
  const cases = fixtures.pool as unknown as PoolCase[];
  it('has fixtures', () => expect(cases.length).toBeGreaterThan(500));
  it.each(cases.map((c, i) => [i, c] as const))('case %i', (_i, c) => {
    const s = settlePool(c.stakes, c.resolution);
    expect(s.payouts).toEqual(c.payouts);
    expect(s.scored).toBe(c.outcome_valid);
    if (c.status === 'RESOLVED') expect(s.kind).toBe('WINNER');
    else if (!c.outcome_valid) expect(s.kind).toBe('EVENT_VOID');
    else expect(['ONE_SIDED_REFUND', 'NO_STAKES']).toContain(s.kind);
    const paid = Object.values(s.payouts).reduce((a, b) => a + b, 0);
    expect(paid).toBe(c.stakes.reduce((a, b) => a + b.amount, 0));
  });
});

describe('challenge settlement matches the M0.2 Python reference', () => {
  const cases = fixtures.challenge as unknown as ChallengeCase[];
  it.each(cases.map((c, i) => [i, c] as const))('case %i', (_i, c) => {
    const t: ChallengeTerms = { proposer: 'p', opponent: 'o', side: c.side, a: c.a, c: c.c };
    let b = newBook();
    if (c.action === 'accept' && c.amount !== null) {
      const r = accept(t, b, 'o', c.amount, 0.5, 1.0);
      if (typeof r === 'string') expect(r).toBe(c.accept_result);
      else {
        expect(c.accept_result).toBe('OK');
        b = r;
      }
    } else if (c.action === 'decline') b = voidOpen(t, b, 'DECLINED');
    else if (c.action === 'withdraw') b = voidOpen(t, b, 'WITHDRAWN');
    else b = voidOpen(t, b, 'EXPIRED');
    b = resolveChallenge(t, b, c.resolution);
    expect(b.released).toEqual(c.final);
    expect(b.atRisk).toBe(c.at_risk);
  });
});

describe('hand-checked boundary cases', () => {
  const st = (seq: number, member: string, side: 'yes' | 'no', amount: number): PoolStake => ({ seq, member, side, amount });

  it('two opposing stakes: winner takes the pool', () => {
    expect(settlePool([st(0, 'a', 'yes', 100), st(1, 'b', 'no', 50)], 'yes').payouts).toEqual({ a: 150 });
  });

  it('residual goes to the largest remainder, ties to the earliest stake', () => {
    // pool 10, winners 1 and 2 on YES (W = 3): 10/3 → 3 r1, 20/3 → 6 r2 → residual 1 to b
    const s = settlePool([st(0, 'a', 'yes', 1), st(1, 'b', 'yes', 2), st(2, 'c', 'no', 7)], 'yes');
    expect(s.payouts).toEqual({ a: 3, b: 7 });
    // equal remainders: earliest first stake wins the residual point
    const t = settlePool([st(0, 'a', 'yes', 1), st(1, 'b', 'yes', 1), st(2, 'c', 'no', 1)], 'yes');
    expect(t.payouts).toEqual({ a: 2, b: 1 });
  });

  it('one-sided valid market refunds and keeps scores', () => {
    const s = settlePool([st(0, 'a', 'yes', 40), st(1, 'b', 'yes', 60)], 'yes');
    expect(s.kind).toBe('ONE_SIDED_REFUND');
    expect(s.payouts).toEqual({ a: 40, b: 60 });
    expect(s.scored).toBe(true);
  });

  it('cancelled market refunds and is not scored', () => {
    const s = settlePool([st(0, 'a', 'yes', 40), st(1, 'b', 'no', 60)], 'CANCELLED');
    expect(s.kind).toBe('EVENT_VOID');
    expect(s.scored).toBe(false);
  });

  it('event-time cutoff refunds late predictions', () => {
    const s = settleWithCutoff(
      [
        { ...st(0, 'a', 'yes', 50), placedAt: 10 },
        { ...st(1, 'b', 'no', 50), placedAt: 20 },
        { ...st(2, 'c', 'yes', 500), placedAt: 30 },
      ],
      'yes',
      25,
    );
    expect(s.payouts).toEqual({ a: 100, c: 500 });
    expect(s.lateRefunds).toEqual({ c: 500 });
  });

  it('pool share and multiplier are display helpers', () => {
    const s = [st(0, 'a', 'yes', 30), st(1, 'b', 'no', 70)];
    expect(poolShare(s, 'yes')).toBeCloseTo(0.3);
    expect(indicativeMultiplier(s, 'yes', 0)).toBeCloseTo(100 / 30);
    expect(poolShare([], 'yes')).toBeNull();
  });

  it('partial challenge acceptance releases the unmatched stake', () => {
    const t: ChallengeTerms = { proposer: 'p', opponent: 'o', side: 'yes', a: 100, c: 300 };
    expect(atRiskFor(t, 150)).toBe(50);
    const b = accept(t, newBook(), 'o', 150, 0, 10);
    if (typeof b === 'string') throw new Error(b);
    expect(b.released).toEqual({ p: 50 });
    expect(resolveChallenge(t, b, 'no').released).toEqual({ p: 50, o: 200 });
    expect(accept(t, newBook(), 'o', 2, 0, 10)).toBe('TOO_SMALL');
    expect(accept(t, newBook(), 'o', 301, 0, 10)).toBe('BAD_AMOUNT');
    expect(accept(t, newBook(), 'p', 100, 0, 10)).toBe('NOT_OPPONENT');
    expect(accept(t, newBook(), 'o', 100, 10, 10)).toBe('EXPIRED');
  });

  it('brier and board thresholds', () => {
    expect(brier(50, 'yes')).toBeCloseTo(0.25);
    expect(brier(90, 'no')).toBeCloseTo(0.81);
    expect(boardStatus(9)).toBe('unranked');
    expect(boardStatus(10)).toBe('provisional');
    expect(boardStatus(20)).toBe('ranked');
  });
});
