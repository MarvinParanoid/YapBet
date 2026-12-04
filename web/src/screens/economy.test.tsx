import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { caps, mockApi, problem, renderApp } from '../test/harness';
import { Rules } from './Rules';
import { Balance } from './Balance';

describe('CF1 Standalone disclosure follows GET /capabilities', () => {
  it('rules: names the currency from economy.currency and never claims chain backing', async () => {
    mockApi({ 'GET /capabilities': () => caps() });
    renderApp(<Rules />);
    await waitFor(() => expect(screen.getByTestId('rules-currency-0').textContent).toContain('internal game currency'));
    const t0 = screen.getByTestId('rules-currency-0').textContent ?? '';
    expect(t0).toMatch(/monetary value/);
    expect(t0).toMatch(/cannot be .*transferred outside/);
    expect(t0).toMatch(/no deposits and no withdrawals/);
    expect(t0).toMatch(/not native YapChain YAP/);
    expect(t0).toMatch(/same name does not mean the same asset/);
    expect(t0).not.toMatch(/credits|\bYC\b/);
    expect(screen.getByTestId('rules-currency-1').textContent).toMatch(/can issue more of this currency, up to a fixed limit/);
  });
  it('technical view: states what the descriptor says, without an issuance number', async () => {
    mockApi({ 'GET /capabilities': () => caps() });
    renderApp(<Rules />);
    const v = await screen.findByTestId('technical-view');
    expect(v.textContent).toContain('YAP (yip, 6 decimals)');
    expect(v.textContent).toContain('0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01');
    expect(v.textContent).toMatch(/Backed by a blockchain\s*No/);
    expect(v.textContent).toMatch(/Value outside YapBet\s*None/);
    expect(v.textContent).toMatch(/Account receipts\s*Not issued in this deployment/);
    expect(v.textContent).not.toMatch(/\bcap\b.*\d{3}/i);
  });
  it('a backed deployment is described as backed (the client follows the flags, not a mode string)', async () => {
    mockApi({ 'GET /capabilities': () => caps({ backed: true }) });
    renderApp(<Rules />);
    await waitFor(() => expect(screen.getByTestId('rules-currency-0').textContent).toMatch(/backed by YAP held on YapChain/));
  });
  it('falls back to the static, conservative copy when the descriptor cannot be loaded', async () => {
    mockApi({ 'GET /capabilities': () => problem(503, 'UNAVAILABLE') });
    renderApp(<Rules />);
    expect((await screen.findByRole('alert', {}, { timeout: 4000 })).textContent).toContain('could not be loaded');
    expect(screen.getByTestId('rules-currency-0').textContent).toMatch(/in-app currency/);
  });
});

describe('welcome amount (claimWelcomeGrant, no account receipt needed)', () => {
  const wallet = (grant: unknown) => ({ as_of: '2026-12-04T10:00:00Z', balance: { available: '0', locked: '0', pending_deposits: '0', pending_withdrawals: '0' }, chain_delayed: false, welcome_grant: grant });
  it('a claimable refusal shows its reason and claiming credits it', async () => {
    let granted = false;
    const calls = mockApi({
      'GET /capabilities': () => caps(),
      'GET /users/me/wallet/history': () => ({ data: [], next_cursor: null }),
      'GET /users/me/wallet': () => wallet(granted
        ? { status: 'CREDITED', amount: '100000000', decided_at: '2026-12-04T10:00:00Z' }
        : { status: 'REFUSED', refusal_reason: 'NOT_YET_ELIGIBLE', claimable: true, amount: '100000000', decided_at: '2026-12-04T10:00:00Z' }),
      'POST /users/me/wallet/welcome-grant/claim': () => { granted = true; return { status: 'CREDITED', amount: '100000000', decided_at: '2026-12-04T10:00:00Z' }; },
    });
    renderApp(<Balance />);
    const card = await screen.findByTestId('grant-waiting');
    expect(card.textContent).toContain('Not available yet');
    (card.querySelector('button') as HTMLButtonElement).click();
    await screen.findByTestId('grant-credited');
    expect(calls.some((c) => c.method === 'POST' && c.path === '/users/me/wallet/welcome-grant/claim' && c.headers.get('idempotency-key'))).toBe(true);
  });
  it('shows no receipts placeholder in Standalone and no chain fields', async () => {
    mockApi({
      'GET /capabilities': () => caps(),
      'GET /users/me/wallet/history': () => ({ data: [], next_cursor: null }),
      'GET /users/me/wallet': () => wallet(null),
    });
    const { container } = renderApp(<Balance />);
    await screen.findByTestId('available');
    await waitFor(() => expect(container.querySelector('[data-pending]')).toBeNull());
    expect(container.textContent).not.toMatch(/Receipts are not available yet/);
  });
  it('a deployment that reports account_receipts still shows the receipts placeholder (not built yet)', async () => {
    mockApi({
      'GET /capabilities': () => caps({ backed: true }),
      'GET /users/me/wallet/history': () => ({ data: [], next_cursor: null }),
      'GET /users/me/wallet': () => wallet(null),
    });
    const { container } = renderApp(<Balance />);
    await waitFor(() => expect(container.querySelector('[data-pending="receipts"]')).not.toBeNull());
  });
});
