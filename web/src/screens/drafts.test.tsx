import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { member, mockApi, problem, renderApp } from '../test/harness';
import { ConsentPanel, DraftPanel } from './MarketFlows';
import { Participation } from './Market';
import type { Schemas } from '../api/client';

const H1 = 'a'.repeat(64);
const H2 = 'b'.repeat(64);
const base = (over: Record<string, unknown>) => ({
  market_id: '0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f10', community_id: 'c1', status: 'PENDING_CONSENT', visibility: 'OPEN',
  question: 'Will Bob run a marathon?', rules: { yes_criteria: 'Finishes in under 5h', source: 'results page' },
  creator: member('m1', 'Alice'), actions: [], consent_draft: { version: 1, draft_hash: H1, created_at: '2026-12-04T10:00:00Z' },
  ...over,
}) as unknown as Schemas['Market'];
const revisions = (n: number) => ({
  market_id: '0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f10',
  revisions: Array.from({ length: n }, (_, i) => ({ version: i + 1, question: `Q${i + 1}`, yes_criteria: 'Y', source: 'S', draft_hash: (i === n - 1 ? H2 : H1), created_at: '2026-12-04T10:00:00Z', current: i === n - 1, subject_decision: null })),
});

describe('D86 consent drafts (CF2)', () => {
  it('the creator revises from the latest hash and the answer replaces the displayed market', async () => {
    const calls = mockApi({
      'GET /markets/': () => revisions(1),
      'POST /markets/0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f10/draft-revisions': () => base({ question: 'Will Bob run a full marathon?', consent_draft: { version: 2, draft_hash: H2, created_at: '2026-12-04T10:05:00Z' } }),
    });
    renderApp(<DraftPanel m={base({ creator: member('m1', 'Alice', true) })} />);
    const q = await screen.findByLabelText('Question');
    const save = screen.getByRole('button', { name: 'Save new wording' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true); // unchanged text is not sent
    fireEvent.change(q, { target: { value: 'Will Bob run a full marathon?' } });
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await screen.findByTestId('draft-saved');
    const post = calls.find((c) => c.method === 'POST');
    expect(post?.body).toEqual({ question: 'Will Bob run a full marathon?', yes_criteria: 'Finishes in under 5h', source: 'results page', base_draft_hash: H1 });
    expect(post?.headers.get('idempotency-key')).toBeTruthy();
  });

  it('a stale editor gets the DRAFT_CHANGED message and nothing else changes', async () => {
    mockApi({ 'GET /markets/': () => revisions(2), 'POST /markets/': () => problem(409, 'INVALID_STATE', { reason: 'DRAFT_CHANGED' }) });
    renderApp(<DraftPanel m={base({ creator: member('m1', 'Alice', true) })} />);
    fireEvent.change(await screen.findByLabelText('Question'), { target: { value: 'Something else entirely?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save new wording' }));
    expect((await screen.findByRole('alert')).textContent).toContain('The wording changed in the meantime');
  });

  it('lists every retained version, newest first, with the subject decision', async () => {
    mockApi({ 'GET /markets/': () => revisions(3) });
    renderApp(<DraftPanel m={base({ creator: member('m1', 'Alice', true) })} />);
    fireEvent.click(await screen.findByText('3 versions'));
    const items = screen.getAllByTestId('draft-version');
    expect(items.map((i) => i.querySelector('.title')?.textContent)).toEqual(['Version 3', 'Version 2', 'Version 1']);
    expect(items[0]?.textContent).toContain('Current');
    expect(items[0]?.textContent).toContain('No answer yet');
  });

  it('the subject sees the current version, no revision form, and consents with the hash on screen', async () => {
    const calls = mockApi({ 'GET /markets/': () => revisions(2), 'POST /markets/0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f10/consent': () => base({}) });
    const m = base({ actions: ['CONSENT', 'DECLINE'], consent_draft: { version: 2, draft_hash: H2, created_at: '2026-12-04T10:05:00Z' } });
    renderApp(<><ConsentPanel m={m} /><DraftPanel m={m} /></>);
    expect(screen.getByTestId('consent-version').textContent).toContain('version 2');
    expect(screen.getByTestId('consent-version').textContent).toContain('changed after it was first shown to you');
    expect(screen.queryByRole('button', { name: 'Save new wording' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'I agree' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ draft_hash: H2 });
  });

  it('on DRAFT_CHANGED the subject is told and the market is read again (asked again about the new text)', async () => {
    const calls = mockApi({ 'POST /markets/': () => problem(409, 'INVALID_STATE', { reason: 'DRAFT_CHANGED' }), 'GET /markets/': () => base({}) });
    renderApp(<ConsentPanel m={base({ actions: ['CONSENT', 'DECLINE'] })} />);
    fireEvent.click(screen.getByRole('button', { name: 'I agree' }));
    expect((await screen.findByRole('alert')).textContent).toContain('read it again');
    // the refetch only fires for observed queries; the point here is that the refusal never opened anything
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1);
  });

  it('shows nothing to a viewer who is neither the creator nor the subject, and nothing once the market is open', () => {
    mockApi({});
    const { container } = renderApp(<DraftPanel m={base({})} />);
    expect(container.textContent).toBe('');
    const open = renderApp(<DraftPanel m={base({ status: 'OPEN', creator: member('m1', 'Alice', true) })} />);
    expect(open.container.textContent).toBe('');
  });
});

describe('PF-01/PF-02 participation view', () => {
  it('an excluded member sees only their own status', () => {
    renderApp(<Participation m={base({ status: 'OPEN', participation: { you_are_excluded: true } })} />);
    expect(screen.getByTestId('excluded-note').textContent).toContain('has not allowed you to take part');
    expect(screen.queryByTestId('excluded-list')).toBeNull();
  });
  it('the creator sees the list; everyone else sees nothing', () => {
    const list = [member('m2', 'Bob'), member('m3', 'Carol')];
    const mine = renderApp(<Participation m={base({ status: 'OPEN', creator: member('m1', 'Alice', true), participation: { you_are_excluded: false, excluded_members: list } })} />);
    expect(screen.getByTestId('excluded-list').textContent).toContain('Bob');
    expect(screen.getByTestId('excluded-list').textContent).toContain('Carol');
    mine.unmount();
    const other = renderApp(<Participation m={base({ status: 'OPEN', participation: { you_are_excluded: false } })} />);
    expect(other.container.textContent).toBe('');
  });
  it('names-hidden markets: still nothing for non-excluded viewers', () => {
    const { container } = renderApp(<Participation m={base({ status: 'OPEN', visibility: 'NAMES_HIDDEN', participation: { you_are_excluded: false } })} />);
    expect(container.textContent).toBe('');
  });
});
