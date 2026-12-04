import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, client, setCsrfToken, unwrap, withRetry } from './client';
import { _resetServerTime, serverNow } from '../lib/serverTime';

function mockFetch(handler: (req: Request) => Response | Promise<Response>) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => handler(input instanceof Request ? input : new Request(input, init)));
}
const json = (body: unknown, status = 200, headers: Record<string, string> = {}): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': status >= 400 ? 'application/problem+json' : 'application/json', ...headers } });

afterEach(() => { setCsrfToken(null); _resetServerTime(); });

describe('api client', () => {
  it('sends X-CSRF-Token only on state-changing requests and Idempotency-Key as given', async () => {
    const seen: Request[] = [];
    mockFetch((r) => { seen.push(r); return json({ data: {}, server_time: new Date().toISOString() }); });
    setCsrfToken('csrf-abcdefghijklmnop');
    await unwrap(client.GET('/auth/session'));
    await unwrap(client.POST('/communities', { params: { header: { 'Idempotency-Key': 'k-1' } }, body: { name: 'x', locale: 'en' } as never }));
    expect(seen[0]?.headers.get('x-csrf-token')).toBeNull();
    expect(seen[1]?.headers.get('x-csrf-token')).toBe('csrf-abcdefghijklmnop');
    expect(seen[1]?.headers.get('idempotency-key')).toBe('k-1');
    expect(seen[1]?.url).toContain('/api/v1/communities');
  });

  it('maps problem+json to ApiError by code with params and request id', async () => {
    mockFetch(() => json({ type: 'about:blank', title: 'x', status: 422, code: 'BELOW_MIN_STAKE', request_id: 'r1', server_time: 't', params: { min_stake: '10000' } }, 422));
    const e = await unwrap(client.GET('/users/me/wallet')).catch((x: unknown) => x);
    expect(e).toBeInstanceOf(ApiError);
    expect((e as ApiError).code).toBe('BELOW_MIN_STAKE');
    expect((e as ApiError).params).toEqual({ min_stake: '10000' });
    expect((e as ApiError).isUnknownOutcome).toBe(false);
  });

  it('treats network failures and 503 as unknown outcome and retries with the same key', async () => {
    let n = 0;
    const keysSeen: string[] = [];
    mockFetch((r) => {
      keysSeen.push(r.headers.get('idempotency-key') ?? '');
      n++;
      if (n === 1) throw new TypeError('network');
      if (n === 2) return json({ type: 'about:blank', title: 's', status: 503, code: 'SERVICE_UNAVAILABLE', request_id: 'r', server_time: 't' }, 503);
      return json({ data: { community_id: 'c' }, server_time: new Date().toISOString() }, 201);
    });
    const r = await withRetry(() => unwrap(client.POST('/communities', { params: { header: { 'Idempotency-Key': 'same' } }, body: { name: 'x', locale: 'en' } as never })), [1, 1]);
    expect(n).toBe(3);
    expect(new Set(keysSeen)).toEqual(new Set(['same']));
    expect(r).toBeTruthy();
  });

  it('does not retry 4xx', async () => {
    let n = 0;
    mockFetch(() => { n++; return json({ type: 'about:blank', title: 'f', status: 403, code: 'FORBIDDEN', request_id: 'r', server_time: 't' }, 403); });
    await expect(withRetry(() => unwrap(client.GET('/users/me/wallet')), [1, 1])).rejects.toMatchObject({ code: 'FORBIDDEN' });
    expect(n).toBe(1);
  });

  it('corrects the clock from server_time', async () => {
    const skew = 3_600_000;
    mockFetch(() => json({ data: {}, server_time: new Date(Date.now() + skew).toISOString() }));
    await unwrap(client.GET('/auth/session'));
    expect(Math.abs(serverNow() - (Date.now() + skew))).toBeLessThan(500);
  });
});
