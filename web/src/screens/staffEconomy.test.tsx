import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { mockApi, problem, renderApp } from '../test/harness';
import { StaffEconomy } from './StaffEconomy';

const freeze = (frozen: boolean) => ({ frozen, cause: null, since: null, source: null });
const economy = (issued: string, remaining: string, budget: string) => ({
  mode_since: '2026-12-04T10:00:00Z', economy_id: '0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01',
  issuance: { cap: '100000000000', issued_total: issued, remaining_cap: remaining, last_issued_at: issued === '0' ? null : '2026-12-04T11:00:00Z' },
  grant_budget: { balance: budget }, liabilities_total: '300000000', withdrawals_freeze: freeze(false), settlement_freeze: freeze(false), exposure_freeze: freeze(true),
  last_invariant_run: { run_id: '0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f02', finished_at: '2026-12-04T11:05:00Z', status: 'PASS' }, as_of: '2026-12-04T11:06:00Z',
});

describe('staff economy view and issuance (OPERATOR, step-up)', () => {
  it('shows the cap, issued total, budget, pauses and last ledger check', async () => {
    mockApi({ 'GET /staff/wallet/economy': () => economy('50000000000', '50000000000', '49000000000') });
    renderApp(<StaffEconomy />);
    expect((await screen.findByTestId('eco-cap')).textContent).toBe('100,000 YAP');
    expect(screen.getByTestId('eco-issued').textContent).toBe('50,000 YAP');
    expect(screen.getByTestId('eco-budget').textContent).toBe('49,000 YAP');
    expect(screen.getByText('Paused')).toBeTruthy(); // exposure freeze
    expect(screen.getAllByText('Running')).toHaveLength(2);
    expect(screen.getByText(/Passed/)).toBeTruthy();
  });

  it('issues with an idempotency key, exact yip, and refreshes the figures; the reason needs 20 characters', async () => {
    let issued = '0';
    const calls = mockApi({
      'GET /staff/wallet/economy': () => economy(issued, issued === '0' ? '100000000000' : '99998000000', issued),
      'POST /staff/wallet/grant-budget/issuance': () => { issued = '2000000'; return { issued: '2000000', issued_total: '2000000', remaining_cap: '99998000000', grant_budget_balance: '2000000', audit_event_id: '0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f03' }; },
    });
    renderApp(<StaffEconomy />);
    fireEvent.change(await screen.findByLabelText('Amount (YAP)'), { target: { value: '2' } });
    const btn = screen.getByRole('button', { name: 'Review' }) as HTMLButtonElement;
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: 'too short' } });
    expect(btn.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: 'Top up the grant budget for week 2' } });
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm issuance' }));
    expect((await screen.findByTestId('issue-done')).textContent).toBe('Issued 2 YAP. Remaining cap: 99,998 YAP.');
    const post = calls.find((c) => c.method === 'POST');
    expect(post?.body).toEqual({ amount: '2000000', confirm_amount: '2000000', reason: 'Top up the grant budget for week 2' });
    expect(post?.headers.get('idempotency-key')).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId('eco-issued').textContent).toBe('2 YAP'));
  });

  it('names the cap refusal and issues nothing', async () => {
    mockApi({
      'GET /staff/wallet/economy': () => economy('0', '5000000', '0'),
      'POST /staff/wallet/grant-budget/issuance': () => problem(409, 'INVALID_STATE', { reason: 'ISSUANCE_CAP_EXCEEDED' }),
    });
    renderApp(<StaffEconomy />);
    fireEvent.change(await screen.findByLabelText('Amount (YAP)'), { target: { value: '9' } });
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: 'Above the cap on purpose' } });
    fireEvent.click(screen.getByRole('button', { name: 'Review' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm issuance' }));
    expect((await screen.findByRole('alert')).textContent).toContain('That amount is above the remaining cap. Nothing was issued.');
  });

  it('NOT_AVAILABLE_IN_MODE is shown as such, not as a missing page', async () => {
    mockApi({ 'GET /staff/wallet/economy': () => problem(404, 'NOT_FOUND', { reason: 'NOT_AVAILABLE_IN_MODE', mode: 'YAPCHAIN_BACKED', capability: 'issuance' }) });
    renderApp(<StaffEconomy />);
    expect((await screen.findByRole('alert')).textContent).toContain('This is not available in this version of YapBet.');
  });
});
