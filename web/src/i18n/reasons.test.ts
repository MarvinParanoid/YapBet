import { describe, expect, it } from 'vitest';
import { en } from './en';
import { ru } from './ru';
import { errorText } from './index';

describe('error text keyed by params.reason', () => {
  it('NOT_AVAILABLE_IN_MODE is its own message, not the generic not-found', () => {
    const generic = errorText(en, 'en', 'NOT_FOUND', {});
    const gated = errorText(en, 'en', 'NOT_FOUND', { reason: 'NOT_AVAILABLE_IN_MODE', mode: 'STANDALONE', capability: 'deposits' });
    expect(gated).not.toBe(generic);
    expect(gated).toContain('not available');
    expect(errorText(ru, 'ru', 'NOT_FOUND', { reason: 'NOT_AVAILABLE_IN_MODE' })).not.toBe(errorText(ru, 'ru', 'NOT_FOUND', {}));
  });
  it('the exclusion refusal, the draft refusals and the issuance cap have their own messages', () => {
    for (const [code, reason] of [['NOT_ELIGIBLE', 'EXCLUDED_BY_CREATOR'], ['INVALID_STATE', 'DRAFT_CHANGED'], ['INVALID_STATE', 'DRAFT_REVISION_LIMIT'], ['INVALID_STATE', 'ALREADY_DECIDED'], ['INVALID_STATE', 'CONSENT_EXPIRED'], ['INVALID_STATE', 'ISSUANCE_CAP_EXCEEDED'], ['RESERVE_FROZEN', 'OPERATOR_PAUSE'], ['RESERVE_FROZEN', 'LEDGER_CHECK_FAILED']] as const) {
      for (const [lang, d] of [['en', en], ['ru', ru]] as const) {
        expect(errorText(d, lang, code, { reason }), `${lang} ${code}:${reason}`).not.toBe(errorText(d, lang, code, {}));
      }
    }
  });
  it('an unknown reason falls back to the code text', () => {
    expect(errorText(en, 'en', 'INVALID_STATE', { reason: 'SOMETHING_NEW' })).toBe(errorText(en, 'en', 'INVALID_STATE', {}));
  });
  it('the exclusion refusal says nothing about anyone else', () => {
    expect(errorText(en, 'en', 'NOT_ELIGIBLE', { reason: 'EXCLUDED_BY_CREATOR' })).not.toMatch(/other|everyone|list of/i);
  });
});
