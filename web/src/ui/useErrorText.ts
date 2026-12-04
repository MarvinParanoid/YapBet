import { ApiError } from '../api/client';
import { useI18n, errorText } from '../i18n';

export function useErrorText(): (e: unknown) => string {
  const { t, lang } = useI18n();
  return (e) => (e instanceof ApiError ? errorText(t, lang, e.code, { ...e.params, retry_after_seconds: e.retryAfter ?? e.params['retry_after_seconds'] }, e.requestId) : errorText(t, lang, 'UNKNOWN', {}, null));
}

/** Field-level message for a pointer from VALIDATION_FAILED (`/stake`, `#query/x`). */
export function fieldError(e: unknown, pointer: string, t: { errors: Record<string, string> }): string | undefined {
  if (!(e instanceof ApiError) || e.code !== 'VALIDATION_FAILED') return undefined;
  const f = e.fieldErrors.find((x) => x.pointer === pointer);
  return f ? (t.errors[f.code] ?? t.errors['VALIDATION_FAILED']) : undefined;
}
