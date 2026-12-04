import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, vi } from 'vitest';
import { setCsrfToken } from '../api/client';

/** Test harness: a fresh QueryClient per render and a fetch double routed by "METHOD /path-prefix". */
export type Handler = (req: Request, body: unknown) => Response | object | Promise<Response | object>;
export type Calls = { method: string; path: string; body: unknown; headers: Headers }[];

export const json = (data: unknown, status = 200): Response =>
  new Response(JSON.stringify(status >= 400 ? data : { data, server_time: new Date().toISOString() }), {
    status,
    headers: { 'content-type': status >= 400 ? 'application/problem+json' : 'application/json' },
  });

export const problem = (status: number, code: string, params: Record<string, unknown> = {}): Response =>
  json({ type: 'about:blank', title: code, status, code, request_id: 'r-1', server_time: new Date().toISOString(), params }, status);

export function mockApi(routes: Record<string, Handler>): Calls {
  const calls: Calls = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const req = input instanceof Request ? input : new Request(input, init);
    const url = new URL(req.url);
    const path = url.pathname.replace('/api/v1', '');
    const text = req.method === 'GET' ? '' : await req.clone().text();
    const body = text ? (JSON.parse(text) as unknown) : undefined;
    calls.push({ method: req.method, path, body, headers: req.headers });
    const key = Object.keys(routes).filter((k) => `${req.method} ${path}`.startsWith(k)).sort((a, b) => b.length - a.length)[0];
    if (!key) return problem(404, 'NOT_FOUND');
    const r = await (routes[key] as Handler)(req, body);
    if (r instanceof Response) return r;
    // a body that already has the envelope (lists: `{data, next_cursor}`) is sent as is
    return 'data' in r ? json(r) && new Response(JSON.stringify({ server_time: new Date().toISOString(), ...r }), { status: 200, headers: { 'content-type': 'application/json' } }) : json(r);
  });
  return calls;
}

export function renderApp(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

afterEach(() => {
  cleanup();
  setCsrfToken(null);
});

export const member = (id: string, name: string, me = false) => ({ member_id: id, cmid: `cmid-${id}`, display_name: name, avatar_hue: 120, is_me: me, status: 'ACTIVE' as const });

export const caps = (over: { backed?: boolean; issuance_bounded?: boolean; external_value?: boolean } = {}) => ({
  mode: over.backed ? 'YAPCHAIN_BACKED' : 'STANDALONE',
  mode_since: '2026-12-04T10:00:00Z',
  economy: {
    id: '0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01',
    backed: over.backed ?? false,
    external_value: over.external_value ?? over.backed ?? false,
    issuance_bounded: over.issuance_bounded ?? !over.backed,
    currency: over.backed ? { code: 'yip', decimals: 6, display_name: 'YAP', symbol: 'YAP' } : { code: 'yip', decimals: 6, display_name: 'YAP credits', symbol: 'YC' },
  },
  capabilities: { deposits: !!over.backed, withdrawals: !!over.backed, chain_status: !!over.backed, reserve_reports: false, welcome_grants: true, account_receipts: !!over.backed, community_log: true, anchoring: false },
  verification: { log_signing: true, anchored: false },
});
