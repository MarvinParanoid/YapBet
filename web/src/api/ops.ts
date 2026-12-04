import { client, unwrap } from './client';
import { keys, useAction } from './hooks';
import { ApiError } from './client';
import { passkeyStepUp } from './passkey';
import type { QueryKey } from '@tanstack/react-query';

/**
 * Generic caller for operations of the frozen OpenAPI whose request bodies are typed at the call site. The path
 * template and path parameters are validated by the server and by the e2e flows; bodies are typed through the
 * `Schemas[...]` argument of each hook below.
 */
type Method = 'POST' | 'PUT' | 'DELETE' | 'GET';
type Call = { method?: Method; path: string; pathParams?: Record<string, string>; headers?: Record<string, string>; body?: unknown };

export function callOp<R>(c: Call, key?: string): Promise<R> {
  const header = { ...(key ? { 'Idempotency-Key': key } : {}), ...(c.headers ?? {}) };
  const opts = { params: { path: c.pathParams ?? {}, header }, ...(c.body !== undefined ? { body: c.body } : {}) } as never;
  const m = c.method ?? 'POST';
  const fn = client[m] as unknown as (p: string, o: never) => Promise<{ data?: R; error?: unknown; response: Response }>;
  return unwrap(fn.call(client, c.path, opts) as never).then((b) => ((b && typeof b === 'object' && 'data' in b ? (b as { data: R }).data : undefined) as R));
}

/** Idempotent action over a path template; invalidates the given queries after success. */
export function useOp<V, R = unknown>(def: (v: V) => Call, invalidate: (v: V) => QueryKey[], onSuccess?: (r: R, v: V) => void, opts: { stepUp?: boolean } = {}) {
  return useAction<V, R>({
    run: (v, key) => (opts.stepUp ? withStepUp(() => callOp<R>(def(v), key)) : callOp<R>(def(v), key)),
    invalidate: (v) => [...invalidate(v), keys.tasks, keys.notifications],
    onSuccess,
  });
}

export const etag = (version: number): string => `"v${version}"`;

/** STEP_UP_REQUIRED: confirm with a passkey, then retry the SAME request with the SAME Idempotency-Key (api.md §2). */
export async function withStepUp<T>(fn: () => Promise<T>): Promise<T> {
  try {
    return await fn();
  } catch (e) {
    if (!(e instanceof ApiError) || e.code !== 'STEP_UP_REQUIRED') throw e;
    await passkeyStepUp();
    return fn();
  }
}
