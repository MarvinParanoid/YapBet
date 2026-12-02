import { describe, expect, it } from 'vitest';
import { advance, balance, locked, reduce, validate, type Action } from './logic';
import { demoAddress, fmtYapNumber, isTestnetAddress, parseYap, yap } from './money';
import { initialState, ME, TEASER_BALANCE } from './seed';
import { PODLIVA_ID, TEASER_TARGETS } from './seedPodliva';
import { communityStats } from './selectors';
import type { AppState } from './types';
import { DAY, HOUR } from './util';

function act(s: AppState, actor: string, a: Action): AppState {
  const st = { ...s, actingAs: actor };
  const err = validate(st, a);
  if (err) throw new Error(`${a.type} by ${actor}: ${err}`);
  return reduce(st, a);
}

describe('YAP amounts', () => {
  it('parses and formats exactly in yip', () => {
    expect(parseYap('420.69')).toBe(420_690_000);
    expect(parseYap('12,5')).toBe(12_500_000);
    expect(parseYap('0.000001')).toBe(1);
    expect(parseYap('0.0000001')).toBeNull();
    expect(parseYap('-1')).toBeNull();
    expect(fmtYapNumber(420_690_000, 'en-GB')).toBe('420.69');
    expect(fmtYapNumber(1_337_000_000, 'en-GB')).toBe('1,337');
    expect(fmtYapNumber(13_333_334, 'ru-RU')).toBe('13,333334');
  });

  it('builds well-formed Bech32m test-network addresses and 64-hex tx ids', () => {
    const s = initialState();
    for (const a of [s.wallet.reserveAddress, s.wallet.withdrawalAddress, demoAddress('x')]) {
      expect(a).toMatch(/^tyap1[02-9ac-hj-np-z]{59}$/);
      expect(isTestnetAddress(a)).toBe(true);
    }
    expect(isTestnetAddress(s.wallet.reserveAddress.replace(/.$/, (c) => (c === 'q' ? 'p' : 'q')))).toBe(false);
    const chain = s.ledger.filter((e) => e.chain);
    expect(chain.length).toBeGreaterThan(0);
    for (const e of chain) {
      expect(e.chain?.yapTxId).toMatch(/^[0-9a-f]{64}$/);
      expect(e.chain?.cometbftHash).toMatch(/^[0-9A-F]{64}$/);
      expect(e.ref.type).toBe('wallet');
      expect(e.communityId).toBeNull();
    }
    // stakes and payouts never carry chain data (Model A: they never touch the chain)
    expect(s.ledger.filter((e) => e.ref.type !== 'wallet' && e.chain)).toHaveLength(0);
  });
});

describe('teaser seed (Podlivychi)', () => {
  const s = initialState();

  it('starts Alex at exactly 420.69 YAP available, one balance across communities', () => {
    expect(balance(s, ME)).toBe(TEASER_BALANCE);
    expect(s.ledger.filter((e) => e.memberId === ME && e.kind === 'welcome_grant')).toHaveLength(1);
    expect(s.ledger.some((e) => (e.kind as string) === 'allowance')).toBe(false);
  });

  it('keeps Alex’s history natural: every movement is a whole number of cents', () => {
    const mine = s.ledger.filter((e) => e.memberId === ME);
    for (const e of mine) expect(Math.abs(e.delta % 10_000)).toBe(0);
    const deposits = mine.filter((e) => e.kind === 'deposit');
    expect(deposits.length).toBeGreaterThanOrEqual(2);
  });

  it('shows 69 settled markets, 404 predictions and 1 337 YAP in open markets', () => {
    const st = communityStats(s, PODLIVA_ID);
    expect(st.settledMarkets).toBe(TEASER_TARGETS.settledMarkets);
    expect(st.predictions).toBe(TEASER_TARGETS.predictions);
    expect(st.openPool).toBe(yap(1337));
    expect(s.communities[PODLIVA_ID]?.members).toHaveLength(12);
  });

  it('keeps every member solvent and every stake within the configured limits', () => {
    const c = s.communities[PODLIVA_ID];
    for (const id of c?.members ?? []) expect(balance(s, id)).toBeGreaterThanOrEqual(0);
    for (const m of Object.values(s.markets).filter((x) => x.communityId === PODLIVA_ID)) {
      for (const p of m.predictions) {
        expect(p.stake).toBeGreaterThanOrEqual(c?.settings.minStake ?? 0);
        expect(p.stake).toBeLessThanOrEqual(c?.settings.stakeCap ?? 0);
        expect(p.memberId).not.toBe(m.resolverId);
      }
    }
  });

  it('GIF flow: 10 YAP on YES in Sprint #42, resolved YES → 15 YAP payout, balance 425.69 YAP', () => {
    let x = act(s, ME, { type: 'PLACE', marketId: 'sprint42', side: 'yes', stake: yap(10), probability: null, reason: '' });
    expect(balance(x, ME)).toBe(yap('410.69'));
    expect(locked(x, ME)).toBeGreaterThanOrEqual(yap(10));
    x = advance(x, 5 * DAY); // past the end of the sprint (close Fri 18:00)
    x = act(x, 'u-petrovich', { type: 'PROPOSE', marketId: 'sprint42', outcome: 'yes', evidence: [{ kind: 'link', label: 'Sprint board' }], eventTime: null, note: '' });
    x = advance(x, 49 * HOUR); // dispute window passes
    const m = x.markets.sprint42;
    expect(m?.settlement?.kind).toBe('WINNER');
    expect(m?.settlement?.payouts[ME]).toBe(yap(15));
    expect(balance(x, ME)).toBe(yap('425.69'));
  });

  it('a withdrawal is sent with mock ids and becomes final when the clock moves', () => {
    let x = act(s, ME, { type: 'WITHDRAW', amount: yap(20) });
    const w = x.ledger[x.ledger.length - 1];
    expect(w?.kind).toBe('withdrawal');
    expect(w?.chain?.status).toBe('sent');
    x = advance(x, HOUR);
    expect(x.ledger.find((e) => e.id === w?.id)?.chain?.status).toBe('final');
    expect(validate({ ...x, actingAs: ME }, { type: 'WITHDRAW', amount: balance(x, ME) + 1 })).toBe('INSUFFICIENT');
    expect(validate({ ...x, actingAs: ME }, { type: 'DEPOSIT', amount: 9_999 })).toBe('BELOW_MIN_DEPOSIT');
  });
});
