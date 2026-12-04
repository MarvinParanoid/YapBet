import createClient, { type Middleware } from 'openapi-fetch';
import type { components, paths } from './schema';
import { observeServerTime } from '../lib/serverTime';

export type Schemas = components['schemas'];
export type Problem = Schemas['Problem'];

export const API_BASE = `${typeof window !== 'undefined' ? window.location.origin : 'http://localhost'}/api/v1`;

// --- CSRF (SEC-CS1): the token comes from getSession().csrf_token and is re-read after every login ---------------
let csrfToken: string | null = null;
export const setCsrfToken = (t: string | null): void => {
  csrfToken = t;
};
export const getCsrfToken = (): string | null => csrfToken;

/** Network-class failures and 5xx other than a clean problem are "unknown outcome" (frontend-integration §6.1). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly params: Record<string, unknown>;
  readonly fieldErrors: NonNullable<Problem['errors']>;
  readonly requestId: string | null;
  readonly retryAfter: number | null;
  constructor(init: {
    status: number;
    code: string;
    params?: Record<string, unknown>;
    fieldErrors?: Problem['errors'];
    requestId?: string | null;
    retryAfter?: number | null;
  }) {
    super(init.code);
    this.name = 'ApiError';
    this.status = init.status;
    this.code = init.code;
    this.params = init.params ?? {};
    this.fieldErrors = init.fieldErrors ?? [];
    this.requestId = init.requestId ?? null;
    this.retryAfter = init.retryAfter ?? null;
  }
  /** The request may or may not have been applied: retry with the SAME Idempotency-Key. */
  get isUnknownOutcome(): boolean {
    return this.code === 'NETWORK' || this.status === 502 || this.status === 503 || this.status === 504 || this.code === 'INTERNAL_ERROR' || this.code === 'SERVICE_UNAVAILABLE';
  }
}

const SAFE = new Set(['GET', 'HEAD', 'OPTIONS']);

const middleware: Middleware = {
  onRequest({ request }) {
    if (!SAFE.has(request.method) && csrfToken) request.headers.set('X-CSRF-Token', csrfToken);
    return request;
  },
};

export const client = createClient<paths>({ baseUrl: API_BASE, credentials: 'same-origin', fetch: (r) => globalThis.fetch(r) });
client.use(middleware);

type Result<T> = { data?: T; error?: unknown; response: Response };

function toApiError(error: unknown, response: Response): ApiError {
  const e = (error ?? {}) as Partial<Problem>;
  const ra = Number(response.headers.get('retry-after'));
  return new ApiError({
    status: response.status,
    code: typeof e.code === 'string' ? e.code : response.status >= 500 ? 'INTERNAL_ERROR' : 'UNKNOWN',
    params: (e.params as Record<string, unknown> | undefined) ?? {},
    fieldErrors: e.errors,
    requestId: e.request_id ?? response.headers.get('x-request-id'),
    retryAfter: Number.isFinite(ra) && ra > 0 ? ra : null,
  });
}

/** Resolve to the response body or throw an ApiError. Records the corrected clock from `server_time`. */
export async function unwrap<T>(p: Promise<Result<T>>): Promise<T> {
  const sentAt = Date.now();
  let r: Result<T>;
  try {
    r = await p;
  } catch {
    throw new ApiError({ status: 0, code: 'NETWORK' });
  }
  if (r.error !== undefined || !r.response.ok) throw toApiError(r.error, r.response);
  const body = r.data as unknown;
  if (body && typeof body === 'object' && 'server_time' in body) {
    observeServerTime((body as { server_time: string }).server_time, sentAt);
  }
  return r.data as T;
}

/** For operations with a `{data, server_time}` envelope. */
export async function unwrapData<T extends { data: unknown }>(p: Promise<Result<T>>): Promise<T['data']> {
  return (await unwrap(p)).data;
}

export const newKey = (): string => crypto.randomUUID();

const sleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));

/** Mutation with up to two automatic retries (1 s, 3 s) on unknown-outcome failures, always the same key. */
export async function withRetry<T>(fn: () => Promise<T>, delays: readonly number[] = [1000, 3000]): Promise<T> {
  for (let i = 0; ; i++) {
    try {
      return await fn();
    } catch (e) {
      const d = delays[i];
      if (!(e instanceof ApiError) || !e.isUnknownOutcome || d === undefined) throw e;
      await sleep(d);
    }
  }
}
