import { useAuth } from '../api/auth';
import { useI18n } from '../i18n';
import { Link } from '../ui/router';
import { useState } from 'react';

export function Account() {
  const { t, lang, setLang } = useI18n();
  const { session, signOut } = useAuth();
  const [busy, setBusy] = useState(false);
  const me = session?.user;
  return (
    <div className="stack">
      <h1>{t.nav.account}</h1>
      <section className="card stack-sm">
        <dl className="facts">
          <dt>{t.auth.displayName}</dt><dd>{me?.display_name}</dd>
          <dt>{t.auth.email}</dt><dd className="num">{me?.email}</dd>
          <dt>{t.nav.language}</dt><dd><button className="btn small" onClick={() => setLang(lang === 'en' ? 'ru' : 'en')}>{lang === 'en' ? 'Русский' : 'English'}</button></dd>
        </dl>
      </section>
      <p className="small muted">{t.account.more}</p>
      <div className="row">
        <Link to="/rules" className="btn">{t.nav.rules}</Link>
        <button className="btn danger" disabled={busy} onClick={() => { setBusy(true); void signOut().finally(() => setBusy(false)); }}>{t.nav.signOut}</button>
      </div>
    </div>
  );
}
