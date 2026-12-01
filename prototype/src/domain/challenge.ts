/**
 * Two-person challenge — a TypeScript port of the accepted M0.2 lifecycle (P-2)
 * (research/economics/yapbet_sim/mechanisms/challenge.py, class TwoPersonChallenge).
 *
 * The proposer backs a side with stake `a` and asks the opponent for up to `c` against it (odds a : c).
 * The opponent may accept any amount F with 1 ≤ F ≤ c; the proposer then risks A = floor(a·F/c) and the
 * unmatched part a − A is released immediately. Winner takes A + F. Event void refunds both.
 */
import type { Resolution, Side } from './pool';

export type ChallengeState =
  | 'OPEN'
  | 'ACCEPTED'
  | 'DECLINED'
  | 'WITHDRAWN'
  | 'EXPIRED'
  | 'VOID_MUTUAL'
  | 'SETTLED'
  | 'VOID_EVENT';

export interface ChallengeTerms {
  proposer: string;
  opponent: string;
  /** Side the proposer backs. */
  side: Side;
  a: number;
  c: number;
}

export interface ChallengeBook {
  state: ChallengeState;
  filled: number;
  atRisk: number;
  /** Points already returned per member (released unmatched part, voids, payouts). */
  released: Record<string, number>;
  resolution: Resolution | null;
  cancelConsents: string[];
}

export type AcceptError = 'NOT_OPEN' | 'NOT_OPPONENT' | 'EXPIRED' | 'BAD_AMOUNT' | 'TOO_SMALL';

export function newBook(): ChallengeBook {
  return { state: 'OPEN', filled: 0, atRisk: 0, released: {}, resolution: null, cancelConsents: [] };
}

export function validateTerms(t: ChallengeTerms): string | null {
  if (t.proposer === t.opponent) return 'SAME_PARTY';
  if (!Number.isInteger(t.a) || !Number.isInteger(t.c) || t.a < 1 || t.c < 1) return 'BELOW_MIN';
  return null;
}

export function impliedProbability(t: Pick<ChallengeTerms, 'a' | 'c'>): number {
  return t.a / (t.a + t.c);
}

/** What the proposer risks if the opponent accepts `amount` (0 means the offer is too small to match). */
export function atRiskFor(t: Pick<ChallengeTerms, 'a' | 'c'>, amount: number): number {
  return Math.floor((t.a * amount) / t.c);
}

function release(b: ChallengeBook, who: string, v: number): Record<string, number> {
  if (!v) return b.released;
  return { ...b.released, [who]: (b.released[who] ?? 0) + v };
}

export function accept(
  t: ChallengeTerms,
  b: ChallengeBook,
  who: string,
  amount: number,
  now: number,
  acceptDeadline: number,
): ChallengeBook | AcceptError {
  if (b.state !== 'OPEN') return 'NOT_OPEN';
  if (who !== t.opponent) return 'NOT_OPPONENT';
  if (now >= acceptDeadline) return 'EXPIRED';
  if (!Number.isInteger(amount) || amount < 1 || amount > t.c) return 'BAD_AMOUNT';
  const atRisk = atRiskFor(t, amount);
  if (atRisk < 1) return 'TOO_SMALL';
  const next = { ...b, filled: amount, atRisk, state: 'ACCEPTED' as const };
  return { ...next, released: release(next, t.proposer, t.a - atRisk) };
}

/** Decline (opponent), withdraw (proposer) or expiry: the proposer gets the full stake back. */
export function voidOpen(t: ChallengeTerms, b: ChallengeBook, state: 'DECLINED' | 'WITHDRAWN' | 'EXPIRED'): ChallengeBook {
  if (b.state !== 'OPEN') return b;
  return { ...b, state, released: release(b, t.proposer, t.a) };
}

export function consentToCancel(t: ChallengeTerms, b: ChallengeBook, who: string): ChallengeBook {
  if (b.state !== 'ACCEPTED' || (who !== t.proposer && who !== t.opponent)) return b;
  const consents = b.cancelConsents.includes(who) ? b.cancelConsents : [...b.cancelConsents, who];
  const next = { ...b, cancelConsents: consents };
  if (consents.includes(t.proposer) && consents.includes(t.opponent)) {
    let released = release(next, t.proposer, b.atRisk);
    released = { ...released, [t.opponent]: (released[t.opponent] ?? 0) + b.filled };
    return { ...next, state: 'VOID_MUTUAL', released };
  }
  return next;
}

export function resolveChallenge(t: ChallengeTerms, b: ChallengeBook, resolution: Resolution): ChallengeBook {
  if (b.state === 'OPEN') return { ...voidOpen(t, b, 'EXPIRED'), resolution };
  if (b.state !== 'ACCEPTED') return { ...b, resolution };
  const pot = b.atRisk + b.filled;
  if (resolution === 'CANCELLED' || resolution === 'INVALID') {
    let released = release(b, t.proposer, b.atRisk);
    released = { ...released, [t.opponent]: (released[t.opponent] ?? 0) + b.filled };
    return { ...b, state: 'VOID_EVENT', released, resolution };
  }
  const winner = resolution === t.side ? t.proposer : t.opponent;
  return { ...b, state: 'SETTLED', released: release(b, winner, pot), resolution };
}

export function escrowed(t: ChallengeTerms, b: ChallengeBook): number {
  return t.a + b.filled;
}
