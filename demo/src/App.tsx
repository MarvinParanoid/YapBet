import { useEffect, useState, type ReactNode } from 'react';
import { balance } from './state/logic';
import { Wallet } from './screens/Wallet';
import { fmtYap } from './ui/format';
import { tasksFor } from './state/selectors';
import { useApp } from './state/store';
import { Avatar, CommunityBadge, displayName, Logo, Skeleton, Toasts, Yap, YapCoin } from './ui/components';
import { ProtoPanel } from './ui/ProtoPanel';
import { Link, useRoute, type Route } from './ui/router';
import { Activity } from './screens/Activity';
import { ChallengeScreen } from './screens/Challenge';
import { CommunityScreen } from './screens/Community';
import { CreateChallenge } from './screens/CreateChallenge';
import { CreateMarket } from './screens/CreateMarket';
import { Design } from './screens/Design';
import { Home } from './screens/Home';
import { Join } from './screens/Join';
import { MarketScreen } from './screens/Market';
import { Profile } from './screens/Profile';
import { Welcome } from './screens/Welcome';

function useThemeAndLang(): void {
  const { s } = useApp();
  const { theme, lang } = s.proto;
  useEffect(() => {
    const mq = window.matchMedia?.('(prefers-color-scheme: dark)');
    const apply = (): void => {
      const dark = theme === 'dark' || (theme === 'system' && (mq?.matches ?? false));
      document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    };
    apply();
    mq?.addEventListener?.('change', apply);
    return () => mq?.removeEventListener?.('change', apply);
  }, [theme]);
  useEffect(() => {
    document.documentElement.lang = lang;
  }, [lang]);
}

function communityOf(route: Route): string | null {
  return 'cid' in route ? route.cid : null;
}

function SideNav({ route }: { route: Route }) {
  const { s, t, tr, lang } = useApp();
  const mine = Object.values(s.communities).filter((c) => c.members.includes(s.actingAs));
  const cid = communityOf(route);
  const tasks = tasksFor(s, s.actingAs).length;
  return (
    <nav className="side" aria-label={t.nav.main}>
      <Link to="/" className="brand">
        <Logo />
        YapBet
      </Link>
      <span className="badge-proto">{t.app.badge}</span>
      <Link to="/wallet" className="side-wallet" aria-current={route.name === 'wallet' ? 'page' : undefined}>
        <span className="kicker">{t.wallet.yourYap}</span>
        <span className="side-wallet-amt"><YapCoin size={22} /><span className="num">{fmtYap(balance(s, s.actingAs), lang)}</span><span className="unit">YAP</span></span>
      </Link>
      <div>
        <p className="navhead">{t.nav.communities}</p>
        <ul className="navlist">
          <li>
            <Link to="/" aria-current={route.name === 'home' ? 'page' : undefined}>
              <span className="grow">{t.home.title}</span>
              {tasks > 0 && <span className="count">{tasks}</span>}
            </Link>
          </li>
          {mine.map((c) => (
            <li key={c.id}>
              <Link to={`/c/${c.id}`} aria-current={cid === c.id ? 'page' : undefined}>
                <CommunityBadge c={c} size="sm" />
                <span className="grow">{tr(c.name)}</span>
              </Link>
            </li>
          ))}
        </ul>
      </div>
      <ul className="navlist">
        <li>
          <Link to="/activity" aria-current={route.name === 'activity' ? 'page' : undefined}>
            {t.nav.activity}
          </Link>
        </li>
        <li>
          <Link to={`/u/${s.actingAs}`} aria-current={route.name === 'profile' ? 'page' : undefined}>
            <span className="who">
              <Avatar id={s.actingAs} />
              {t.nav.profile}
            </span>
          </Link>
        </li>
      </ul>
      <div className="side-foot">
        <Link to="/design" className="small muted">{t.nav.design}</Link>
      </div>
    </nav>
  );
}

function TopBar({ onProto }: { onProto: () => void }) {
  const { s, t, lang } = useApp();
  return (
    <header className="topbar">
      <Link to="/" className="brand">
        <Logo size={24} />
        YapBet
      </Link>
      <span className="row" style={{ gap: 8 }}>
        <Link to="/wallet" className="top-wallet" aria-label={`${t.wallet.yourYap}: ${t.yap(balance(s, s.actingAs))}`}>
          <Yap n={balance(s, s.actingAs)} />
        </Link>
        <button type="button" className="btn ghost small" onClick={onProto} aria-haspopup="dialog">⚙ {t.nav.prototype}</button>
        <Avatar id={s.actingAs} />
        <span className="sr-only">{displayName(s.members[s.actingAs], lang)}</span>
      </span>
      <span className="sr-only">{t.app.badge}</span>
    </header>
  );
}

function TabBar({ route }: { route: Route }) {
  const { s, t } = useApp();
  const cid = communityOf(route);
  const firstCommunity = cid ?? Object.values(s.communities).find((c) => c.members.includes(s.actingAs))?.id;
  return (
    <nav className="tabbar" aria-label={t.nav.main}>
      <Link to="/" aria-current={route.name === 'home' ? 'page' : undefined}>
        <span className="ico" aria-hidden="true">⌂</span>
        {t.nav.communities}
      </Link>
      <Link to={firstCommunity ? `/c/${firstCommunity}/boards` : '/'} aria-current={route.name === 'community' && route.tab === 'boards' ? 'page' : undefined}>
        <span className="ico" aria-hidden="true">≡</span>
        {t.community.tabs.boards}
      </Link>
      <Link to="/activity" aria-current={route.name === 'activity' ? 'page' : undefined}>
        <span className="ico" aria-hidden="true">◷</span>
        {t.nav.activity}
      </Link>
      <Link to={`/u/${s.actingAs}`} aria-current={route.name === 'profile' ? 'page' : undefined}>
        <span className="ico" aria-hidden="true">◉</span>
        {t.nav.profile}
      </Link>
    </nav>
  );
}

function Screen({ route }: { route: Route }): ReactNode {
  switch (route.name) {
    case 'home':
      return <Home />;
    case 'join':
      return <Join code={route.code} />;
    case 'community':
      return <CommunityScreen cid={route.cid} tab={route.tab} />;
    case 'market':
      return <MarketScreen cid={route.cid} mid={route.mid} receipt={route.receipt} />;
    case 'newMarket':
      return <CreateMarket cid={route.cid} />;
    case 'newChallenge':
      return <CreateChallenge cid={route.cid} opponent={route.opponent} />;
    case 'challenge':
      return <ChallengeScreen cid={route.cid} chid={route.chid} />;
    case 'activity':
      return <Activity />;
    case 'profile':
      return <Profile uid={route.uid} />;
    case 'design':
      return <Design />;
    case 'wallet':
      return <Wallet view={route.view} />;
    default:
      return <NotFound />;
  }
}

function NotFound() {
  const { t } = useApp();
  return (
    <div className="content single">
      <main id="main" tabIndex={-1} className="stack">
        <h1>404</h1>
        <p>{t.common.notFound}</p>
        <Link to="/" className="btn">
          {t.common.goHome}
        </Link>
      </main>
    </div>
  );
}

/** Simulated loading state (prototype switch): shows skeletons for 0.7 s after each navigation. */
function WithLoading({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const id = window.setTimeout(() => setReady(true), 700);
    return () => window.clearTimeout(id);
  }, []);
  if (ready) return <>{children}</>;
  return (
    <div className="content single">
      <main id="main" tabIndex={-1}>
        <Skeleton lines={6} />
      </main>
    </div>
  );
}

export function App() {
  useThemeAndLang();
  const { s, t } = useApp();
  const route = useRoute();
  const [proto, setProto] = useState(false);

  const needsWelcome = (!s.onboarded && route.name !== 'join' && route.name !== 'design') || route.name === 'welcome';

  return (
    <>
      {/* Hash routing: the skip link moves focus instead of changing the hash. */}
      <a
        className="skip"
        href="#main"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById('main')?.focus();
        }}
      >
        {t.app.skip}
      </a>
      {needsWelcome ? (
        <Welcome />
      ) : (
        <div className="shell">
          <SideNav route={route} />
          <div style={{ minWidth: 0 }}>
            <TopBar onProto={() => setProto(true)} />
            {s.proto.showLoading ? (
              <WithLoading key={JSON.stringify(route)}>
                <Screen route={route} />
              </WithLoading>
            ) : (
              <Screen route={route} />
            )}
          </div>
          <TabBar route={route} />
        </div>
      )}
      <button type="button" className="proto-fab" onClick={() => setProto(true)} aria-haspopup="dialog">
        ⚙ {t.nav.prototype}
      </button>
      <ProtoPanel open={proto} onClose={() => setProto(false)} />
      <Toasts />
    </>
  );
}
