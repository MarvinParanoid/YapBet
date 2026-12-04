import { afterEach, describe, expect, it, vi } from 'vitest';
import { callOp, etag, withStepUp } from './ops';
import { ApiError } from './client';
import { evidenceFrom } from '../lib/evidence';

vi.mock('./passkey', () => ({ passkeyStepUp: vi.fn(async () => undefined) }));

const problem = (status: number, code: string): Response =>
  new Response(JSON.stringify({ type: 'about:blank', title: 't', status, code, request_id: 'r', server_time: 't' }), { status, headers: { 'content-type': 'application/problem+json' } });

afterEach(() => vi.restoreAllMocks());

describe('ops', () => {
  it('formats the If-Match ETag as "v<version>"', () => expect(etag(7)).toBe('"v7"'));
  it('turns one text box into link or note evidence', () => {
    expect(evidenceFrom('')).toEqual([]);
    expect(evidenceFrom('https://example.org/x')).toEqual([{ kind: 'LINK', url: 'https://example.org/x' }]);
    expect(evidenceFrom('I saw it')).toEqual([{ kind: 'NOTE', text: 'I saw it' }]);
  });
  it('sends path params, Idempotency-Key and extra headers; handles 204', async () => {
    const seen: Request[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (i, init) => { const r = new Request(i as RequestInfo, init); seen.push(r); return new Response(null, { status: 204 }); });
    const out = await callOp({ method: 'PUT', path: '/communities/{community_id}/members/{member_id}/role', pathParams: { community_id: 'c1', member_id: 'm1' }, headers: { 'If-Match': etag(3) }, body: { role: 'ADMIN' } }, 'key-1');
    expect(out).toBeUndefined();
    expect(seen[0]?.url).toMatch(/\/communities\/c1\/members\/m1\/role$/);
    expect(seen[0]?.method).toBe('PUT');
    expect(seen[0]?.headers.get('if-match')).toBe('"v3"');
    expect(seen[0]?.headers.get('idempotency-key')).toBe('key-1');
  });
  it('step-up: confirms with a passkey and retries the same call once', async () => {
    const { passkeyStepUp } = await import('./passkey');
    let n = 0;
    const r = await withStepUp(async () => { n++; if (n === 1) throw new ApiError({ status: 403, code: 'STEP_UP_REQUIRED' }); return 'ok'; });
    expect(r).toBe('ok');
    expect(n).toBe(2);
    expect(passkeyStepUp).toHaveBeenCalledTimes(1);
    await expect(withStepUp(async () => { throw new ApiError({ status: 403, code: 'FORBIDDEN' }); })).rejects.toMatchObject({ code: 'FORBIDDEN' });
    void problem;
  });
});
