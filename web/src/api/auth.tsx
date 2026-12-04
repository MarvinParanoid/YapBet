import { createContext, useCallback, useContext, useEffect, useMemo, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ApiError, client, setCsrfToken, unwrap, unwrapData, newKey, type Schemas } from './client';
import { keys, setSessionLostHandler, useSessionQuery } from './hooks';
import { go } from '../ui/router';

export type SessionInfo = Schemas['SessionInfo'];

type Auth = {
  status: 'loading' | 'out' | 'in';
  session: SessionInfo | null;
  /** Adopt a session returned by a login operation: re-reads the CSRF token (SEC-CS1) and refreshes caches. */
  adopt: (s: SessionInfo) => void;
  signOut: () => Promise<void>;
};

const Ctx = createContext<Auth>({ status: 'loading', session: null, adopt: () => {}, signOut: async () => {} });
export const useAuth = (): Auth => useContext(Ctx);

const RETURN_KEY = 'yb.return';
export function rememberReturn(path: string): void {
  try {
    sessionStorage.setItem(RETURN_KEY, path);
  } catch {
    /* storage may be unavailable */
  }
}
export function takeReturn(): string {
  try {
    const v = sessionStorage.getItem(RETURN_KEY);
    sessionStorage.removeItem(RETURN_KEY);
    return v && v.startsWith('/') && !v.startsWith('//') ? v : '/';
  } catch {
    return '/';
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const q = useSessionQuery();
  const session = q.data ?? null;

  useEffect(() => {
    setCsrfToken(session?.csrf_token ?? null);
  }, [session]);

  useEffect(() => {
    setSessionLostHandler(() => {
      const here = window.location.pathname + window.location.search;
      if (!/^\/(login|auth|signup)/.test(here)) rememberReturn(here);
      setCsrfToken(null);
      qc.setQueryData(keys.session, null);
      go('/login', { replace: true });
    });
  }, [qc]);

  const adopt = useCallback(
    (s: SessionInfo) => {
      setCsrfToken(s.csrf_token);
      qc.setQueryData(keys.session, s);
    },
    [qc],
  );

  const signOut = useCallback(async () => {
    try {
      await unwrap(client.POST('/auth/logout'));
    } catch (e) {
      if (!(e instanceof ApiError)) throw e;
    }
    setCsrfToken(null);
    qc.clear();
    qc.setQueryData(keys.session, null);
    try {
      sessionStorage.clear();
    } catch {
      /* ignore */
    }
    go('/login', { replace: true });
  }, [qc]);

  const value = useMemo<Auth>(
    () => ({ status: q.isPending ? 'loading' : session ? 'in' : 'out', session, adopt, signOut }),
    [q.isPending, session, adopt, signOut],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

// --- login operations (SEC-L1..L12) -------------------------------------------------------------------------------
export const requestEmailLogin = (email: string, locale: 'en' | 'ru') =>
  unwrapData(client.POST('/auth/login-requests', { body: { email, locale } }));

/** The 8-digit code is bound to this browser by the HttpOnly __Host-yb_login cookie set by requestEmailLogin. */
export const verifyLoginCode = (code: string) =>
  unwrapData(
    client.POST('/auth/login-requests/verify', {
      // The handle cookie is HttpOnly and sent by the browser itself; openapi-fetch never serialises cookie params.
      params: { cookie: { '__Host-yb_login': '' } },
      body: { code: code.replace(/\s/g, '') },
    }),
  );

export const previewLoginLink = (token: string) => unwrapData(client.POST('/auth/login-links/preview', { body: { token } }));
export const consumeLoginLink = (token: string) => unwrapData(client.POST('/auth/login-links/consume', { body: { token } }));

export const completeSignup = (body: Schemas['SignupRequest']) => unwrapData(client.POST('/auth/signup', { body }));

export { newKey };
