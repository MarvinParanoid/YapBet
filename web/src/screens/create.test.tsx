import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { member, mockApi, problem, renderApp } from '../test/harness';
import { Create } from './Create';

const community = { community_id: 'c1', name: 'Club', status: 'OPEN', active_member_count: 4 };
const members = ['Alice', 'Bob', 'Carol', 'Dave'].map((n, i) => ({ member: member(`m${i + 1}`, n, i === 0), role: 'MEMBER' }));
const setup = (create?: () => Response | object) =>
  mockApi({
    'GET /communities/c1/members': () => ({ data: members }),
    'GET /communities/c1': () => community,
    ...(create ? { 'POST /communities/c1/markets': create } : {}),
  });
const fill = (): void => {
  fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'Will it rain on Friday?' } });
  fireEvent.click(screen.getByLabelText(/not about violence/));
};

describe('PF-01/PF-02 exclusions picker at market creation', () => {
  it('offers active members except the creator, the resolver and the reviewer', async () => {
    setup();
    renderApp(<Create cid="c1" kind="market" opponent={null} />);
    const box = await screen.findByTestId('exclusions');
    expect([...box.querySelectorAll('label.check')].map((l) => l.textContent?.trim())).toEqual(['Bob', 'Carol', 'Dave']);
    fireEvent.change(screen.getByLabelText(/^Reviewer/), { target: { value: 'm3' } });
    expect([...box.querySelectorAll('label.check')].map((l) => l.textContent?.trim())).toEqual(['Bob', 'Dave']);
    fireEvent.change(screen.getByLabelText(/^Resolver/), { target: { value: 'm2' } });
    expect([...box.querySelectorAll('label.check')].map((l) => l.textContent?.trim())).toEqual(['Dave']);
  });

  it('sends excluded_member_ids for the chosen members only, and drops a member who became the resolver', async () => {
    const calls = setup(() => ({ market_id: 'mk1' }));
    renderApp(<Create cid="c1" kind="market" opponent={null} />);
    const box = await screen.findByTestId('exclusions');
    fireEvent.click(box.querySelector('input[type=checkbox]') as HTMLInputElement); // Bob
    fireEvent.click(box.querySelectorAll('input[type=checkbox]')[2] as HTMLInputElement); // Dave
    fireEvent.change(screen.getByLabelText(/^Resolver/), { target: { value: 'm2' } }); // Bob becomes the resolver: no longer excludable
    fill();
    fireEvent.click(screen.getByRole('button', { name: 'Create market' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const body = calls.find((c) => c.method === 'POST')?.body as Record<string, unknown>;
    expect(body['excluded_member_ids']).toEqual(['m4']);
    expect(body['resolver_member_id']).toBe('m2');
  });

  it('omits the field when nobody is chosen', async () => {
    const calls = setup(() => ({ market_id: 'mk1' }));
    renderApp(<Create cid="c1" kind="market" opponent={null} />);
    await screen.findByTestId('exclusions');
    fill();
    fireEvent.click(screen.getByRole('button', { name: 'Create market' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(Object.keys(calls.find((c) => c.method === 'POST')?.body as object)).not.toContain('excluded_member_ids');
  });

  it('shows the server pointer error under the picker', async () => {
    setup(() => problem(400, 'VALIDATION_FAILED', {}));
    renderApp(<Create cid="c1" kind="market" opponent={null} />);
    const box = await screen.findByTestId('exclusions');
    fireEvent.click(box.querySelector('input[type=checkbox]') as HTMLInputElement);
    fill();
    fireEvent.click(screen.getByRole('button', { name: 'Create market' }));
    await screen.findByRole('alert');
  });

  it('caps the list at 20 members', async () => {
    const many = Array.from({ length: 23 }, (_, i) => ({ member: member(`x${i}`, `Member ${i}`, i === 0), role: 'MEMBER' }));
    mockApi({ 'GET /communities/c1/members': () => ({ data: many }), 'GET /communities/c1': () => community });
    renderApp(<Create cid="c1" kind="market" opponent={null} />);
    const box = await screen.findByTestId('exclusions');
    const boxes = [...box.querySelectorAll('input[type=checkbox]')] as HTMLInputElement[];
    boxes.slice(0, 20).forEach((b) => fireEvent.click(b));
    expect(boxes.slice(20).every((b) => b.disabled)).toBe(true);
  });
});
