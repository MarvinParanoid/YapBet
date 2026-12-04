import { useEffect, useMemo, useState } from 'react';
import { QueryClientProvider } from '@tanstack/react-query';
import { AuthProvider, rememberReturn, useAuth } from './api/auth';
import { makeQueryClient, useNotifications, useTasks } from './api/hooks';
import { dictFor, I18nContext, makeYap, useI18n, type I18n } from './i18n';
import type { Lang } from './lib/format';
import { Link, go, useRoute, type Route } from './ui/router';
import { ToastProvider } from './ui/toasts';
import { Logo, Skeleton } from './ui/components';
import { AuthLink, Login, LoginVerify, Signup } from './screens/Auth';
import { Invitation } from './screens/Invitation';
import { Home } from './screens/Home';
import { Community } from './screens/Community';
import { Create } from './screens/Create';
import { MarketScreen } from './screens/Market';
import { ChallengeScreen } from './screens/Challenge';
import { Balance } from './screens/Balance';
import { Account } from './screens/Account';
import { Rules } from './screens/Rules';
import { Staff } from './screens/Staff';
import { NotFound } from './screens/System';

const LANG_KEY = 'yb.lang';
function initialLang(): Lang {
  try {
    const s = localStorage.getItem(LANG_KEY);
    if (s === 'en' || s === 'ru') return s;
  } catch {
    /* storage unavailable */
  }
  return typeof navigator !== 'undefined' && navigator.language.toLowerCase().startsWith('ru') ? 'ru' : 'en';
}

const PUBLIC: ReadonlySet<Route['name']> = new Set(['login', 'loginVerify', 'authLink', 'signup', 'rules', 'invite', 'staff']);

function Shell() {
  const route = useRoute();
  const { status, session } = useAuth();
  const { t } = useI18n();
  const authed = status === 'in';

  useEffect(() => {
    if (status === 'out' && !PUBLIC.has(route.name)) {
      rememberReturn(window.location.pathname + window.location.search);
      go('/login', { replace: true });
    }
  }, [status, route.name]);

  const pageTitle = t.app.name;
  useEffect(() => {
    document.title = pageTitle;
  }, [pageTitle]);

  if (status === 'loading') {
    return (
      <main id="main" tabIndex={-1}>
        <Skeleton lines={4} />
      </main>
    );
  }
  if (status === 'out' && !PUBLIC.has(route.name)) return null;

  const narrow = route.name === 'login' || route.name === 'loginVerify' || route.name === 'authLink' || route.name === 'signup';
  return (
    <>
      <a className="skip" href="#main">{t.app.skip}</a>
      <TopBar authed={authed} route={route} name={session?.user.display_name ?? ''} />
      <main id="main" tabIndex={-1} className={narrow ? 'narrow' : ''}>
        <Screen route={route} />
      </main>
      {authed && <BottomNav route={route} />}
    </>
  );
}

function Screen({ route }: { route: Route }) {
  switch (route.name) {
    case 'login': return <Login />;
    case 'loginVerify': return <LoginVerify />;
    case 'authLink': return <AuthLink />;
    case 'signup': return <Signup />;
    case 'home': return <Home tab={route.tab} />;
    case 'invite': return <Invitation code={route.code} />;
    case 'community': return <Community cid={route.cid} tab={route.tab} />;
    case 'create': return <Create cid={route.cid} kind={route.kind} opponent={route.opponent} />;
    case 'market': return <MarketScreen cid={route.cid} mid={route.mid} />;
    case 'challenge': return <ChallengeScreen cid={route.cid} chid={route.chid} />;
    case 'balance': return <Balance />;
    case 'account': return <Account />;
    case 'rules': return <Rules />;
    case 'staff': return <Staff />;
    default: return <NotFound />;
  }
}

function useUnread(enabled: boolean): number {
  const n = useNotifications(enabled);
  return enabled ? n.items.filter((x) => !x.read_at).length : 0;
}
function useWaiting(enabled: boolean): number {
  const t = useTasks(enabled);
  return enabled ? t.items.length : 0;
}

function navItems(t: ReturnType<typeof useI18n>['t']) {
  return [
    { to: '/', label: t.nav.home, match: (r: Route) => r.name === 'home' || r.name === 'community' || r.name === 'market' || r.name === 'challenge' || r.name === 'create' },
    { to: '/balance', label: t.nav.balance, match: (r: Route) => r.name === 'balance' },
    { to: '/account', label: t.nav.account, match: (r: Route) => r.name === 'account' },
    { to: '/rules', label: t.nav.rules, match: (r: Route) => r.name === 'rules' },
  ];
}

function TopBar({ authed, route, name }: { authed: boolean; route: Route; name: string }) {
  const { t, lang, setLang } = useI18n();
  const unread = useUnread(authed);
  const waiting = useWaiting(authed);
  return (
    <header className="topbar">
      <Link to="/" className="brand"><Logo size={26} /> {t.app.name}</Link>
      {authed && (
        <nav className="topnav" aria-label={t.nav.menu}>
          {navItems(t).map((i) => (
            <Link key={i.to} to={i.to} aria-current={i.match(route) ? 'page' : undefined}>{i.label}</Link>
          ))}
        </nav>
      )}
      <span className="spacer" />
      {authed && (waiting + unread > 0) && <Link to="/?tab=waiting" className="pill acid" aria-label={`${t.nav.activity}: ${waiting + unread}`}>{waiting + unread}</Link>}
      <button type="button" className="btn small ghost" onClick={() => setLang(lang === 'en' ? 'ru' : 'en')} aria-label={`${t.nav.language}: ${lang === 'en' ? 'RU' : 'EN'}`}>{lang === 'en' ? 'RU' : 'EN'}</button>
      {authed && <span className="sr-only">{t.nav.me} {name}</span>}
    </header>
  );
}

function BottomNav({ route }: { route: Route }) {
  const { t } = useI18n();
  return (
    <nav className="bottomnav" aria-label={t.nav.menu}>
      {navItems(t).map((i) => (
        <Link key={i.to} to={i.to} aria-current={i.match(route) ? 'page' : undefined}>{i.label}</Link>
      ))}
    </nav>
  );
}

export function App() {
  const [qc] = useState(makeQueryClient);
  const [lang, setLangState] = useState<Lang>(initialLang);
  const pseudo = typeof window !== 'undefined' && new URLSearchParams(window.location.search).has('pseudo');
  const i18n = useMemo<I18n>(
    () => ({
      lang,
      t: dictFor(lang, pseudo),
      setLang: (l) => {
        setLangState(l);
        try {
          localStorage.setItem(LANG_KEY, l);
        } catch {
          /* ignore */
        }
      },
      yap: makeYap(lang),
    }),
    [lang, pseudo],
  );
  useEffect(() => {
    document.documentElement.lang = lang;
  }, [lang]);
  return (
    <I18nContext.Provider value={i18n}>
      <QueryClientProvider client={qc}>
        <AuthProvider>
          <ToastProvider>
            <Shell />
          </ToastProvider>
        </AuthProvider>
      </QueryClientProvider>
    </I18nContext.Provider>
  );
}
