import { useEffect, useState, type FormEvent } from 'react';
import { ApiError } from '../api/client';
import { completeSignup, consumeLoginLink, previewLoginLink, requestEmailLogin, takeReturn, useAuth, verifyLoginCode, type SessionInfo } from '../api/auth';
import type { Schemas } from '../api/client';
import { useI18n } from '../i18n';
import { ErrorNote } from '../ui/components';
import { Link, go } from '../ui/router';
import { useErrorText, fieldError } from '../ui/useErrorText';

const TERMS_VERSION = import.meta.env.VITE_TERMS_VERSION ?? '2026-12';
const EMAIL_KEY = 'yb.login.email';
const TICKET_KEY = 'yb.signup';
const WELCOME_KEY = 'yb.welcome';

type Signup = { ticket: string; email: string };
const store = {
  get: (k: string): string | null => {
    try {
      return sessionStorage.getItem(k);
    } catch {
      return null;
    }
  },
  set: (k: string, v: string): void => {
    try {
      sessionStorage.setItem(k, v);
    } catch {
      /* ignore */
    }
  },
  del: (k: string): void => {
    try {
      sessionStorage.removeItem(k);
    } catch {
      /* ignore */
    }
  },
};

/** Common tail of every login path: signed in -> adopt + return; sign-up required -> keep the single-use ticket. */
function useFinish() {
  const { adopt } = useAuth();
  return (r: Schemas['EmailLoginResult']): void => {
    if (r.status === 'SIGNED_IN') {
      adopt(r.session as SessionInfo);
      go(takeReturn(), { replace: true });
    } else {
      store.set(TICKET_KEY, JSON.stringify({ ticket: r.signup_ticket, email: r.email } satisfies Signup));
      go('/signup', { replace: true });
    }
  };
}

export function Login() {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const { status } = useAuth();
  const [email, setEmail] = useState(store.get(EMAIL_KEY) ?? '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    if (status === 'in') go(takeReturn(), { replace: true });
  }, [status]);
  const submit = async (e: FormEvent): Promise<void> => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await requestEmailLogin(email.trim(), lang);
      store.set(EMAIL_KEY, email.trim());
      go('/login/verify');
    } catch (x) {
      setError(x);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="stack" onSubmit={submit} noValidate>
      <div className="stack-sm">
        <span className="kicker">{t.app.name}</span>
        <h1>{t.auth.loginTitle}</h1>
        <p className="muted">{t.auth.loginLead}</p>
      </div>
      <div className="field">
        <label htmlFor="email">{t.auth.email}</label>
        <input id="email" name="email" type="email" autoComplete="email" inputMode="email" required value={email} onChange={(e) => setEmail(e.target.value)} aria-invalid={!!fieldError(error, '/email', t)} />
        {fieldError(error, '/email', t) && <span className="error">{fieldError(error, '/email', t)}</span>}
      </div>
      {error ? <ErrorNote text={err(error)} /> : null}
      <button className="btn primary" type="submit" aria-disabled={busy || !email.trim()} disabled={busy || !email.trim()}>
        {busy ? t.auth.sending : t.auth.send}
      </button>
      <p className="small muted"><Link to="/rules">{t.auth.readRules}</Link> · <Link to="/staff">{t.auth.staffEntry}</Link></p>
    </form>
  );
}

export function LoginVerify() {
  const { t } = useI18n();
  const err = useErrorText();
  const finish = useFinish();
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const submit = async (e: FormEvent): Promise<void> => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      finish(await verifyLoginCode(code));
    } catch (x) {
      setError(x);
    } finally {
      setBusy(false);
    }
  };
  const digits = code.replace(/\s/g, '');
  return (
    <form className="stack" onSubmit={submit} noValidate>
      <div className="stack-sm">
        <h1>{t.auth.checkTitle}</h1>
        <p className="muted">{t.auth.checkLead}</p>
        {store.get(EMAIL_KEY) && <p className="num small">{store.get(EMAIL_KEY)}</p>}
      </div>
      <div className="field">
        <label htmlFor="code">{t.auth.code}</label>
        <input id="code" name="code" className="code-input" inputMode="numeric" autoComplete="one-time-code" maxLength={9} value={code} onChange={(e) => setCode(e.target.value.replace(/[^\d ]/g, ''))} />
      </div>
      {error ? <ErrorNote text={err(error)} /> : null}
      <button className="btn primary" type="submit" disabled={busy || !/^\d{8}$/.test(digits)} aria-disabled={busy || !/^\d{8}$/.test(digits)}>
        {t.auth.verify}
      </button>
      <Link to="/login" className="small">{t.auth.differentEmail}</Link>
    </form>
  );
}

/** `/auth/verify#t=<token>`: the token stays in the URL fragment (SEC-L9); previewed, then consumed on confirmation. */
export function AuthLink() {
  const { t } = useI18n();
  const err = useErrorText();
  const finish = useFinish();
  const token = new URLSearchParams(window.location.hash.replace(/^#/, '')).get('t') ?? '';
  const [preview, setPreview] = useState<Schemas['LoginLinkPreview'] | null>(null);
  const [error, setError] = useState<unknown>(token ? null : new ApiError({ status: 400, code: 'TOKEN_INVALID' }));
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!token) return;
    let live = true;
    previewLoginLink(token).then((p) => live && setPreview(p), (e) => live && setError(e));
    return () => {
      live = false;
    };
  }, [token]);
  const go_ = async (): Promise<void> => {
    setBusy(true);
    try {
      finish(await consumeLoginLink(token));
    } catch (x) {
      setError(x);
      setBusy(false);
    }
  };
  return (
    <div className="stack">
      <h1>{t.auth.linkTitle}</h1>
      {preview && (
        <>
          <p>{t.auth.linkLead(preview.email_masked)}</p>
          {!preview.this_device && <div className="note warn" role="note">{t.auth.linkOtherDevice}</div>}
          <button className="btn primary" type="button" onClick={go_} disabled={busy}>{t.auth.linkContinue}</button>
        </>
      )}
      {error ? <ErrorNote text={err(error)} /> : null}
    </div>
  );
}

export function Signup() {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const { adopt } = useAuth();
  const raw = store.get(TICKET_KEY);
  const ticket: Signup | null = raw ? (JSON.parse(raw) as Signup) : null;
  const [name, setName] = useState('');
  const [age, setAge] = useState(false);
  const [terms, setTerms] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    if (!ticket) go('/login', { replace: true });
  }, [ticket]);
  if (!ticket) return null;
  const submit = async (e: FormEvent): Promise<void> => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const s = await completeSignup({ signup_ticket: ticket.ticket, display_name: name.trim(), locale: lang, age_confirmed: true, terms_version: TERMS_VERSION });
      store.del(TICKET_KEY);
      store.set(WELCOME_KEY, '1');
      adopt(s);
      go(takeReturn(), { replace: true });
    } catch (x) {
      setError(x);
    } finally {
      setBusy(false);
    }
  };
  const nameErr = fieldError(error, '/display_name', t);
  return (
    <form className="stack" onSubmit={submit} noValidate>
      <div className="stack-sm">
        <h1>{t.auth.signupTitle}</h1>
        <p className="muted">{t.auth.signupLead(ticket.email)}</p>
      </div>
      <div className="field">
        <label htmlFor="dn">{t.auth.displayName}</label>
        <input id="dn" name="display_name" maxLength={40} autoComplete="nickname" value={name} onChange={(e) => setName(e.target.value)} aria-invalid={!!nameErr} aria-describedby="dn-h" />
        <span id="dn-h" className="hint">{t.auth.displayNameHint}</span>
        {nameErr && <span className="error">{nameErr}</span>}
      </div>
      <label className="check"><input type="checkbox" checked={age} onChange={(e) => setAge(e.target.checked)} /> <span>{t.auth.age}</span></label>
      <label className="check"><input type="checkbox" checked={terms} onChange={(e) => setTerms(e.target.checked)} /> <span>{t.auth.terms} <Link to="/rules" target="_blank">{t.auth.readRules}</Link></span></label>
      {error ? <ErrorNote text={err(error)} /> : null}
      <button className="btn primary" type="submit" disabled={busy || !age || !terms || !name.trim()} aria-disabled={busy || !age || !terms || !name.trim()}>
        {t.auth.create}
      </button>
    </form>
  );
}

export const WELCOME_FLAG = WELCOME_KEY;
