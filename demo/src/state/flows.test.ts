/**
 * The owner's mocked end-to-end flows A–I (M0.4.4), driven through the same validate()/reduce() path as the UI.
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { advance, balance, challengeStatus, marketStatus, reduce, validate, type Action, type MarketDraft } from './logic';
import { forecastBoard, economicBoard, hiddenAggregates, recentActivity, scoredForecasts, visibleParticipants } from './selectors';
import { freshUserState, initialState, ME } from './seed';
import type { AppState, ErrorCode } from './types';
import { DAY, HOUR, sum } from './util';

/** The M0.4.1 flows were written in points; one old point is 0.1 YAP = 100 000 yip (all M0.2 arithmetic is unit-free). */
const P = 100_000;

let s: AppState;

function act(actor: string, a: Action): ErrorCode | null {
  s = { ...s, actingAs: actor };
  const err = validate(s, a);
  if (!err) s = reduce(s, a);
  return err;
}
function ok(actor: string, a: Action): void {
  expect(act(actor, a)).toBeNull();
}
const lastId = (prefix: string): string => {
  const keys = Object.keys(prefix === 'm' ? s.markets : s.challenges).filter((k) => k.startsWith(prefix));
  return keys.sort((x, y) => Number(x.slice(prefix.length)) - Number(y.slice(prefix.length))).at(-1) ?? '';
};
const marketByQuestion = (needle: string): string =>
  Object.values(s.markets).find((m) => (typeof m.question === 'string' ? m.question : m.question.en).includes(needle))?.id ?? '';

function conserved(state: AppState): void {
  // Every yip that entered through the wallet (grant, deposits, minus withdrawals) is either in a balance or still
  // locked in an unsettled stake.
  const allowances = sum(state.ledger.filter((e) => e.ref.type === 'wallet').map((e) => e.delta));
  const balances = sum(state.ledger.map((e) => e.delta));
  const lockedMarkets = sum(Object.values(state.markets).filter((m) => !m.settlement).flatMap((m) => m.predictions.map((p) => p.stake)));
  const lockedChallenges = sum(Object.values(state.challenges).map((c) => c.terms.a + c.book.filled - sum(Object.values(c.book.released))));
  expect(balances + lockedMarkets + lockedChallenges).toBe(allowances);
}

const draft = (over: Partial<MarketDraft> = {}): MarketDraft => ({
  communityId: 'c-lighthouse', question: 'Will the staging cluster be retired before New Year?',
  criteria: 'YES if staging-old has no running pods on 31 December 23:59.', source: 'Cluster dashboard', ambiguity: 'invalid',
  resolverId: 'u-ilya', reviewerId: null, subjectId: null, closeAt: s.now + 2 * DAY, resolveBy: s.now + 4 * DAY, visibility: 'open', ...over,
});

beforeEach(() => {
  s = initialState();
});

describe('seed', () => {
  it('is internally consistent', () => {
    conserved(s);
    for (const c of Object.values(s.communities)) for (const m of c.members) expect(balance(s, m)).toBeGreaterThanOrEqual(0);
    expect(s.invitations).toEqual(['c-allot']);
  });
  it('builds a fresh-user variant', () => {
    const f = freshUserState();
    expect(Object.values(f.communities).some((c) => c.members.includes(ME))).toBe(false);
    conserved(f);
  });
});

describe('A. join a community (YAP: one balance, one welcome grant)', () => {
  it('moves no YAP for an existing member and credits the welcome grant only on the first join', () => {
    const before = balance(s, ME);
    ok(ME, { type: 'JOIN', communityId: 'c-allot' });
    expect(balance(s, ME)).toBe(before);
    const f = freshUserState();
    s = { ...f, actingAs: ME };
    ok(ME, { type: 'JOIN', communityId: 'c-allot' });
    expect(balance(s, ME)).toBe(100_000_000);
    ok(ME, { type: 'JOIN', communityId: 'c-lighthouse' });
    expect(balance(s, ME)).toBe(100_000_000);
    s = initialState();
    ok(ME, { type: 'JOIN', communityId: 'c-allot' });
    expect(act(ME, { type: 'JOIN', communityId: 'c-allot' })).toBe('ALREADY_MEMBER');
    expect(s.invitations).not.toContain('c-allot');
  });
});

describe('B. binary market: create, opposing predictions, close, resolve, pay out', () => {
  it('runs end to end with exact payouts', () => {
    const before = { me: balance(s, ME), mira: balance(s, 'u-mira') };
    ok(ME, { type: 'CREATE_MARKET', draft: draft() });
    const id = lastId('m');
    ok(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 100 * P, probability: 70, reason: '' });
    ok('u-mira', { type: 'PLACE', marketId: id, side: 'no', stake: 50 * P, probability: 40, reason: '' });
    // Lighthouse allows disclosed resolver positions in Open markets; Hidden Identity markets never do (flow I).
    expect(validate({ ...s, actingAs: 'u-ilya' }, { type: 'PLACE', marketId: id, side: 'no', stake: 10 * P, probability: 40, reason: '' })).toBeNull();
    s = advance(s, 2 * DAY);
    const m = s.markets[id];
    expect(m && marketStatus(s, m)).toBe('closed');
    expect(act(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 10 * P, probability: 70, reason: '' })).toBe('CLOSED');
    expect(act('u-ilya', { type: 'PROPOSE', marketId: id, outcome: 'yes', evidence: [], eventTime: null, note: '' })).toBe('EVIDENCE_REQUIRED');
    ok('u-ilya', { type: 'PROPOSE', marketId: id, outcome: 'yes', evidence: [{ kind: 'link', label: 'dashboard', url: 'https://example.invalid' }], eventTime: null, note: '' });
    s = advance(s, 48 * HOUR);
    const settled = s.markets[id];
    expect(settled?.settlement?.kind).toBe('WINNER');
    expect(settled?.settlement?.payouts).toEqual({ [ME]: 150 * P });
    expect(balance(s, ME)).toBe(before.me + 50 * P);
    expect(balance(s, 'u-mira')).toBe(before.mira - 50 * P);
    conserved(s);
  });

  it('rejects boundary cases', () => {
    ok(ME, { type: 'CREATE_MARKET', draft: draft() });
    const id = lastId('m');
    expect(act(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 0, probability: 60, reason: '' })).toBe('BELOW_MIN');
    expect(act(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 251 * P, probability: 60, reason: '' })).toBe('OVER_CAP');
    s = { ...s, proto: { ...s.proto, probabilityMode: 'required' } };
    expect(act(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 10 * P, probability: null, reason: '' })).toBe('PROBABILITY_REQUIRED');
    s = { ...s, proto: { ...s.proto, probabilityMode: 'optional' } };
    expect(act(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 10 * P, probability: 100, reason: '' })).toBe('BAD_PROBABILITY');
    ok(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 200 * P, probability: 60, reason: '' });
    expect(act(ME, { type: 'PLACE', marketId: id, side: 'no', stake: 10 * P, probability: 60, reason: '' })).toBe('OTHER_SIDE');
    expect(act(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 51 * P, probability: 60, reason: '' })).toBe('OVER_CAP');
    ok(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 50 * P, probability: null, reason: '' });
    expect(s.markets[id]?.predictions[0]?.stake).toBe(250 * P);
    expect(act(ME, { type: 'CREATE_MARKET', draft: draft({ question: 'Will Sam get fired this year?' }) })).toBe('PROHIBITED_TOPIC');
    expect(act(ME, { type: 'CREATE_MARKET', draft: draft({ closeAt: s.now - 1 }) })).toBe('BAD_DATES');
  });

  it('a prediction without a forecast is settled but never scored (no artificial Brier)', () => {
    expect(s.proto.probabilityMode).toBe('optional');
    ok(ME, { type: 'CREATE_MARKET', draft: draft() });
    const id = lastId('m');
    ok('u-sam', { type: 'PLACE', marketId: id, side: 'yes', stake: 20 * P, probability: null, reason: '' });
    ok('u-mira', { type: 'PLACE', marketId: id, side: 'no', stake: 20 * P, probability: 40, reason: '' });
    s = advance(s, 2 * DAY);
    ok('u-ilya', { type: 'PROPOSE', marketId: id, outcome: 'yes', evidence: [{ kind: 'note', label: 'n' }], eventTime: null, note: '' });
    ok(ME, { type: 'FINALIZE_NOW', marketId: id });
    expect(s.markets[id]?.settlement?.payouts['u-sam']).toBe(40 * P);
    expect(scoredForecasts(s, 'c-lighthouse').filter((f) => f.marketId === id).map((f) => f.memberId)).toEqual(['u-mira']);
  });

  it('optional-probability experiment accepts a prediction without a forecast', () => {
    s = { ...s, proto: { ...s.proto, probabilityMode: 'optional' } };
    ok(ME, { type: 'CREATE_MARKET', draft: draft() });
    ok(ME, { type: 'PLACE', marketId: lastId('m'), side: 'yes', stake: 10 * P, probability: null, reason: '' });
  });
});

describe('C. challenge with partial acceptance', () => {
  it('releases unmatched stake and settles', () => {
    const startMe = balance(s, ME);
    const startKenji = balance(s, 'u-kenji');
    ok(ME, { type: 'CREATE_CHALLENGE', draft: {
      communityId: 'c-padel', opponentId: 'u-kenji', claim: 'I win Thursday’s first set', criteria: 'Score card photo.', side: 'yes',
      a: 100 * P, c: 200 * P, acceptDeadline: s.now + DAY, closeAt: s.now + 3 * DAY, arbiterId: null, probability: 60,
    } });
    const id = lastId('ch');
    expect(balance(s, ME)).toBe(startMe - 100 * P);
    expect(act('u-kenji', { type: 'ACCEPT_CHALLENGE', challengeId: id, amount: 1, probability: 40 })).toBe('TOO_SMALL');
    expect(act('u-kenji', { type: 'ACCEPT_CHALLENGE', challengeId: id, amount: 201 * P, probability: 40 })).toBe('BAD_AMOUNT');
    expect(act(ME, { type: 'ACCEPT_CHALLENGE', challengeId: id, amount: 50 * P, probability: 40 })).toBe('NOT_OPPONENT');
    ok('u-kenji', { type: 'ACCEPT_CHALLENGE', challengeId: id, amount: 120 * P, probability: 40 });
    expect(s.challenges[id]?.book.atRisk).toBe(60 * P);
    expect(balance(s, ME)).toBe(startMe - 60 * P); // 40 unmatched released at acceptance
    s = advance(s, 3 * DAY);
    const ch = s.challenges[id];
    expect(ch && challengeStatus(s, ch)).toBe('awaiting_outcome');
    ok('u-kenji', { type: 'PROPOSE_CHALLENGE', challengeId: id, outcome: 'yes', evidence: [{ kind: 'image', label: 'score.jpg' }] });
    ok(ME, { type: 'RESPOND_CHALLENGE', challengeId: id, response: 'confirmed' });
    expect(balance(s, ME)).toBe(startMe + 120 * P);
    expect(balance(s, 'u-kenji')).toBe(startKenji - 120 * P);
    conserved(s);
  });

  it('disagreement without an arbiter voids the challenge; silence confirms', () => {
    ok(ME, { type: 'CREATE_CHALLENGE', draft: {
      communityId: 'c-padel', opponentId: 'u-zoe', claim: 'Rain cancels Thursday', criteria: 'Club cancels the session.', side: 'yes',
      a: 50 * P, c: 50 * P, acceptDeadline: s.now + DAY, closeAt: s.now + 2 * DAY, arbiterId: null, probability: null,
    } });
    const id = lastId('ch');
    const start = balance(s, ME);
    ok('u-zoe', { type: 'ACCEPT_CHALLENGE', challengeId: id, amount: 50 * P, probability: null });
    s = advance(s, 2 * DAY);
    ok(ME, { type: 'PROPOSE_CHALLENGE', challengeId: id, outcome: 'yes', evidence: [{ kind: 'note', label: 'It rained' }] });
    ok('u-zoe', { type: 'RESPOND_CHALLENGE', challengeId: id, response: 'disagreed' });
    expect(s.challenges[id]?.book.state).toBe('VOID_EVENT');
    expect(balance(s, ME)).toBe(start + 50 * P);
    conserved(s);
  });

  it('the seeded offer from Sam can be accepted partially', () => {
    const id = Object.values(s.challenges).find((c) => c.terms.proposer === 'u-sam')?.id ?? '';
    ok(ME, { type: 'ACCEPT_CHALLENGE', challengeId: id, amount: 40 * P, probability: 20 });
    expect(s.challenges[id]?.book.atRisk).toBe(100 * P);
    expect(s.challenges[id]?.book.released).toEqual({ 'u-sam': 50 * P });
  });
});

describe('D. one-sided valid market refunds and keeps scores', () => {
  it('refunds every stake and still scores', () => {
    const id = marketByQuestion('ficus');
    ok(ME, { type: 'PROPOSE', marketId: id, outcome: 'yes', evidence: [{ kind: 'image', label: 'ficus.jpg' }], eventTime: null, note: '' });
    ok(ME, { type: 'FINALIZE_NOW', marketId: id });
    const m = s.markets[id];
    expect(m?.settlement?.kind).toBe('ONE_SIDED_REFUND');
    expect(m?.settlement?.scored).toBe(true);
    expect(m?.settlement?.payouts).toEqual({ 'u-sam': 30 * P, 'u-priya': 20 * P, 'u-ilya': 15 * P });
    expect(s.ledger.filter((e) => e.ref.id === id && e.kind === 'refund').length).toBe(3);
    expect(forecastBoard(s, 'c-lighthouse').find((r) => r.memberId === 'u-sam')?.n).toBeGreaterThan(0);
  });
});

describe('E. cancel an invalid market', () => {
  it('refunds stakes without scoring forecasts', () => {
    const id = marketByQuestion('Riga');
    const nBefore = forecastBoard(s, 'c-lighthouse').find((r) => r.memberId === 'u-mira')?.n ?? 0;
    expect(act(ME, { type: 'CANCEL_MARKET', marketId: id, reason: '' })).toBe('MISSING_FIELDS');
    ok(ME, { type: 'CANCEL_MARKET', marketId: id, reason: 'The meetup itself was cancelled.' });
    const m = s.markets[id];
    expect(m && marketStatus(s, m)).toBe('cancelled');
    expect(m?.settlement?.kind).toBe('EVENT_VOID');
    expect(m?.settlement?.scored).toBe(false);
    expect(forecastBoard(s, 'c-lighthouse').find((r) => r.memberId === 'u-mira')?.n ?? 0).toBe(nBefore);
    conserved(s);
  });
});

describe('F. dispute a resolution', () => {
  it('reaches a reviewed outcome through an eligible admin', () => {
    const id = marketByQuestion('release 4.2');
    expect(act('u-dmitri', { type: 'DISPUTE', marketId: id, reason: 'x' })).toBe('NOT_PARTICIPANT');
    ok(ME, { type: 'DISPUTE', marketId: id, reason: 'The dashboard showed 97 %, the last tenant moved on Monday.' });
    const d = s.markets[id]?.resolution?.dispute;
    expect(d?.reviewer).toMatchObject({ kind: 'admin', memberId: 'u-mira' });
    expect(act(ME, { type: 'DECIDE', marketId: id, decision: 'no' })).toBe('NOT_ELIGIBLE');
    ok('u-mira', { type: 'DECIDE', marketId: id, decision: 'no' });
    expect(s.markets[id]?.settlement?.outcome).toBe('no');
    conserved(s);
  });

  it('falls back to a refund when nobody is eligible', () => {
    const pid = Object.values(s.markets).find((m) => m.communityId === 'c-padel')?.id ?? '';
    ok(ME, { type: 'PLACE', marketId: pid, side: 'no', stake: 20 * P, probability: 30, reason: '' });
    s = advance(s, 4 * DAY);
    ok('u-zoe', { type: 'PROPOSE', marketId: pid, outcome: 'yes', evidence: [{ kind: 'note', label: 'Email from club' }], eventTime: null, note: '' });
    ok(ME, { type: 'DISPUTE', marketId: pid, reason: 'The email offers 20:30, not 20:00.' });
    const m = s.markets[pid];
    expect(m?.resolution?.dispute?.reviewer.kind).toBe('none');
    expect(m?.settlement?.kind).toBe('EVENT_VOID');
  });

  it('an eligible admin can turn a disputed outcome into a refund', () => {
    ok(ME, { type: 'CREATE_MARKET', draft: draft({ resolverId: 'u-dmitri' }) });
    const id = lastId('m');
    ok('u-mira', { type: 'PLACE', marketId: id, side: 'yes', stake: 20 * P, probability: 60, reason: '' });
    ok('u-olya', { type: 'PLACE', marketId: id, side: 'no', stake: 20 * P, probability: 40, reason: '' });
    s = advance(s, 2 * DAY);
    ok('u-dmitri', { type: 'PROPOSE', marketId: id, outcome: 'yes', evidence: [{ kind: 'note', label: 'n' }], eventTime: null, note: '' });
    ok('u-olya', { type: 'DISPUTE', marketId: id, reason: 'Criteria not met.' });
    expect(s.markets[id]?.resolution?.dispute?.reviewer).toMatchObject({ kind: 'admin', memberId: ME });
    ok(ME, { type: 'DECIDE', marketId: id, decision: 'INVALID' });
    expect(s.markets[id]?.settlement?.kind).toBe('EVENT_VOID');
  });

  it('is decided by a vote of eligible members when no admin is neutral', () => {
    ok(ME, { type: 'CREATE_MARKET', draft: draft({ resolverId: 'u-dmitri' }) });
    const id = lastId('m');
    ok(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 20 * P, probability: 60, reason: '' });
    ok('u-mira', { type: 'PLACE', marketId: id, side: 'yes', stake: 20 * P, probability: 60, reason: '' });
    ok('u-olya', { type: 'PLACE', marketId: id, side: 'no', stake: 20 * P, probability: 40, reason: '' });
    s = advance(s, 2 * DAY);
    ok('u-dmitri', { type: 'PROPOSE', marketId: id, outcome: 'yes', evidence: [{ kind: 'note', label: 'n' }], eventTime: null, note: '' });
    ok('u-olya', { type: 'DISPUTE', marketId: id, reason: 'Criteria not met.' });
    const d = s.markets[id]?.resolution?.dispute;
    expect(d?.reviewer.kind).toBe('vote');
    expect(d?.reviewer.eligible.sort()).toEqual(['u-ilya', 'u-priya', 'u-sam']);
    expect(act(ME, { type: 'VOTE', marketId: id, vote: 'yes' })).toBe('NOT_ELIGIBLE');
    ok('u-sam', { type: 'VOTE', marketId: id, vote: 'no' });
    ok('u-priya', { type: 'VOTE', marketId: id, vote: 'no' });
    expect(s.markets[id]?.settlement).toBeNull();
    s = advance(s, 48 * HOUR); // vote window ends; majority NO
    expect(s.markets[id]?.settlement?.outcome).toBe('no');
    conserved(s);
  });
});

describe('G. leaderboards', () => {
  it('economic and forecasting boards are computed separately', () => {
    const econ = economicBoard(s, 'c-lighthouse');
    const fc = forecastBoard(s, 'c-lighthouse');
    expect(econ.length).toBe(7);
    expect(fc.some((r) => r.status === 'ranked')).toBe(true);
    expect(fc.some((r) => r.status === 'unranked')).toBe(true);
    expect(sum(econ.map((r) => r.net))).toBe(0);
  });
});

describe('M0.4.1 rules', () => {
  it('forecasting board orders everyone with 10+ forecasts by Brier, provisional included', () => {
    const fc = forecastBoard(s, 'c-lighthouse');
    const eligible = fc.filter((r) => r.status !== 'unranked');
    const briers = eligible.map((r) => r.meanBrier ?? 9);
    expect(briers).toEqual([...briers].sort((a, b) => a - b));
    expect(fc.slice(eligible.length).every((r) => r.status === 'unranked')).toBe(true);
    expect(eligible.some((r) => r.status === 'provisional')).toBe(true);
  });
  it('activity never reveals participation in Hidden Identity markets', () => {
    const items = recentActivity(s, 'c-lighthouse', 200);
    const hidden = new Set(Object.values(s.markets).filter((m) => m.visibility === 'hidden').map((m) => m.id));
    expect(items.some((i) => hidden.has(i.ref.id) && (i.kind === 'predicted' || i.kind === 'commented' || i.kind === 'disputed'))).toBe(false);
    expect(items.some((i) => i.kind === 'predicted')).toBe(true);
    expect(visibleParticipants(s.markets['demo']!)).toEqual([]);
  });
});

describe('H. receipts', () => {
  it('every prediction action produces a receipt bound to the log', () => {
    ok(ME, { type: 'CREATE_MARKET', draft: draft() });
    const id = lastId('m');
    ok(ME, { type: 'PLACE', marketId: id, side: 'yes', stake: 10 * P, probability: 55, reason: '' });
    ok(ME, { type: 'REVISE', marketId: id, probability: 65 });
    const rs = s.receipts.filter((r) => r.marketId === id);
    expect(rs.map((r) => r.action)).toEqual(['placed', 'revised']);
    const entry = s.log.find((e) => e.communityId === 'c-lighthouse' && e.index === rs[0]?.logIndex);
    expect(entry?.hash).toBe(rs[0]?.entryHash);
    expect(rs[0]?.rulesHash).toBe(s.markets[id]?.rulesHash);
  });
  it('the community log is hash-chained (mock digests)', () => {
    const log = s.log.filter((e) => e.communityId === 'c-lighthouse');
    log.forEach((e, i) => {
      expect(e.index).toBe(i);
      if (i > 0) expect(e.prevHash).toBe(log[i - 1]?.hash);
    });
  });
});

describe('I. Hidden Identity market', () => {
  it('needs at least four members and three predictors before aggregates', () => {
    expect(act(ME, { type: 'CREATE_MARKET', draft: draft({ communityId: 'c-padel', resolverId: 'u-kenji', visibility: 'hidden' }) })).toBe('HIDDEN_NEEDS_4');
    const book = marketByQuestion('Master and Margarita');
    const m = s.markets[book];
    expect(m && hiddenAggregates(s, m).shown).toBe(false);
    ok(ME, { type: 'PLACE', marketId: book, side: 'yes', stake: 20 * P, probability: 55, reason: '' });
    const m2 = s.markets[book];
    // the new prediction is not visible until the next 30-minute batch
    expect(m2 && hiddenAggregates(s, m2).shown).toBe(false);
    s = advance(s, 31 * 60_000);
    const m3 = s.markets[book];
    const agg = m3 && hiddenAggregates(s, m3);
    expect(agg?.shown).toBe(true);
    expect(agg?.countLabel).toBe('3–4');
    expect((agg?.yesSharePct ?? 1) % 5).toBe(0);
  });
  it('the resolver may not predict in a Hidden Identity market', () => {
    const demo = marketByQuestion('demo run');
    expect(act('u-ilya', { type: 'PLACE', marketId: demo, side: 'yes', stake: 10 * P, probability: 50, reason: '' })).toBe('RESOLVER_CANNOT_PREDICT');
  });
});
