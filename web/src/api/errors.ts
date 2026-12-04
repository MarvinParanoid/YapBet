import { ApiError } from './client';

/** What the UI should do after a given error code (frontend-integration §5, §6.4). */
export type ErrorEffect = 'refetch-item' | 'refetch-balance' | 'session' | 'step-up' | 'banner' | 'inline' | 'none';

const REFETCH = new Set([
  'MARKET_CLOSED',
  'NOT_ELIGIBLE',
  'CHALLENGE_EXPIRED',
  'DISPUTE_WINDOW_CLOSED',
  'ALREADY_CLAIMANT',
  'INVALID_STATE',
  'TERMS_CHANGED',
  'VERSION_CONFLICT',
]);

export function effectOf(e: ApiError): ErrorEffect {
  if (e.code === 'NOT_AUTHENTICATED') return 'session';
  if (e.code === 'STEP_UP_REQUIRED') return 'step-up';
  if (REFETCH.has(e.code)) return 'refetch-item';
  if (e.code === 'INSUFFICIENT_BALANCE') return 'refetch-balance';
  if (e.code === 'SETTLEMENT_FROZEN' || e.code === 'MAINTENANCE' || e.code === 'RESERVE_FROZEN') return 'banner';
  if (e.code === 'VALIDATION_FAILED') return 'inline';
  return 'none';
}

/** Error codes the UI must be able to name; kept in sync with the OpenAPI document by errors.test.ts (T-API-06). */
export function isApiError(e: unknown): e is ApiError {
  return e instanceof ApiError;
}
