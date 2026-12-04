import { client, unwrapData } from './client';
import type { SessionInfo } from './auth';

/**
 * WebAuthn through the browser's own JSON helpers (`parse*OptionsFromJSON`, `toJSON`): no library, no key material
 * in the page. Staff sign in with a passkey (LOGIN) and re-confirm with one (STEP_UP) before staff actions.
 */
type PKC = typeof PublicKeyCredential & {
  parseRequestOptionsFromJSON(o: unknown): PublicKeyCredentialRequestOptions;
  parseCreationOptionsFromJSON(o: unknown): PublicKeyCredentialCreationOptions;
};
const PK = (): PKC => PublicKeyCredential as unknown as PKC;

export const passkeysSupported = (): boolean => typeof PublicKeyCredential !== 'undefined' && 'parseRequestOptionsFromJSON' in PublicKeyCredential;

export async function passkeyLogin(): Promise<SessionInfo> {
  const opts = await unwrapData(client.POST('/auth/passkeys/authentication/begin', { body: { purpose: 'LOGIN' } }));
  const cred = (await navigator.credentials.get({ publicKey: PK().parseRequestOptionsFromJSON(opts.public_key) })) as PublicKeyCredential | null;
  if (!cred) throw new Error('cancelled');
  const r = await unwrapData(client.POST('/auth/passkeys/authentication/finish', { body: { ceremony_id: opts.ceremony_id, credential: cred.toJSON() as never } }));
  if (r.purpose !== 'LOGIN') throw new Error('unexpected result');
  return r.session;
}

export async function passkeyStepUp(): Promise<void> {
  const opts = await unwrapData(client.POST('/auth/passkeys/authentication/begin', { body: { purpose: 'STEP_UP' } }));
  const cred = (await navigator.credentials.get({ publicKey: PK().parseRequestOptionsFromJSON(opts.public_key) })) as PublicKeyCredential | null;
  if (!cred) throw new Error('cancelled');
  await unwrapData(client.POST('/auth/passkeys/authentication/finish', { body: { ceremony_id: opts.ceremony_id, credential: cred.toJSON() as never } }));
}

/** Staff enrolment: the operator's one-time code travels in X-Staff-Enrolment-Code (SEC-PK3, DEC-4). */
export async function passkeyRegister(enrolmentCode: string, name: string, key: string): Promise<void> {
  const headers: Record<string, string> = enrolmentCode ? { 'X-Staff-Enrolment-Code': enrolmentCode } : {};
  const opts = await unwrapData(client.POST('/auth/passkeys/registration/begin', { params: { header: headers } as never }));
  const cred = (await navigator.credentials.create({ publicKey: PK().parseCreationOptionsFromJSON(opts.public_key) })) as PublicKeyCredential | null;
  if (!cred) throw new Error('cancelled');
  await unwrapData(client.POST('/auth/passkeys/registration/finish', { params: { header: { 'Idempotency-Key': key } }, body: { ceremony_id: opts.ceremony_id, credential: cred.toJSON() as never, name } }));
}
