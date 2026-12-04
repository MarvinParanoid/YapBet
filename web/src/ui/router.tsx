import { useEffect, useSyncExternalStore, type AnchorHTMLAttributes, type MouseEvent, type ReactNode } from 'react';

/** History-API router (production paths, FE-4). Focus management ported from demo/src/ui/router.tsx. */
export type CommunityTab = 'markets' | 'challenges' | 'activity' | 'members' | 'board' | 'settings';
export type HomeTab = 'waiting' | 'activity' | 'notifications';

/** The 12 screens of the re-scoped alpha (alpha-rescope §7): tabs, dialogs and route variants of one component. */
export type Route =
  | { name: 'login' }
  | { name: 'loginVerify' }
  | { name: 'authLink' }
  | { name: 'signup' }
  | { name: 'home'; tab: HomeTab }
  | { name: 'invite'; code: string }
  | { name: 'community'; cid: string; tab: CommunityTab }
  | { name: 'create'; cid: string; kind: 'market' | 'challenge'; opponent: string | null }
  | { name: 'market'; cid: string; mid: string }
  | { name: 'challenge'; cid: string; chid: string }
  | { name: 'balance' }
  | { name: 'account' }
  | { name: 'rules' }
  | { name: 'staff' }
  | { name: 'notFound' };

const TABS: readonly string[] = ['markets', 'challenges', 'activity', 'members', 'board', 'settings'];
const HOME_TABS: readonly string[] = ['waiting', 'activity', 'notifications'];

export function parse(pathname: string, search = ''): Route {
  const p = pathname.split('/').filter(Boolean).map(decodeURIComponent);
  const q = new URLSearchParams(search);
  const [a, b, c, d] = p;
  if (p.length === 0) {
    const tab = q.get('tab') ?? 'waiting';
    return { name: 'home', tab: (HOME_TABS.includes(tab) ? tab : 'waiting') as HomeTab };
  }
  if (a === 'login') return b === 'verify' ? { name: 'loginVerify' } : { name: 'login' };
  if (a === 'auth' && b === 'verify') return { name: 'authLink' };
  if (a === 'signup') return { name: 'signup' };
  if (a === 'balance') return { name: 'balance' };
  if (a === 'account') return { name: 'account' };
  if (a === 'staff') return { name: 'staff' };
  if (a === 'rules') return { name: 'rules' };
  if (a === 'i' && b) return { name: 'invite', code: b };
  if (a === 'c' && b) {
    if (!c) return { name: 'community', cid: b, tab: 'markets' };
    if (TABS.includes(c)) return { name: 'community', cid: b, tab: c as CommunityTab };
    if (c === 'm' && d) return { name: 'market', cid: b, mid: d };
    if (c === 'new') return { name: 'create', cid: b, kind: q.get('kind') === 'challenge' ? 'challenge' : 'market', opponent: q.get('opponent') };
    if (c === 'ch' && d) return { name: 'challenge', cid: b, chid: d };
  }
  return { name: 'notFound' };
}

// --- location store ------------------------------------------------------------------------------------------
const listeners = new Set<() => void>();
const snapshot = (): string => window.location.pathname + window.location.search;
const subscribe = (fn: () => void): (() => void) => {
  listeners.add(fn);
  window.addEventListener('popstate', fn);
  return () => {
    listeners.delete(fn);
    window.removeEventListener('popstate', fn);
  };
};

function focusMain(): void {
  window.requestAnimationFrame(() => {
    document.getElementById('main')?.focus({ preventScroll: true });
    window.scrollTo({ top: 0 });
  });
}

export function go(path: string, opts: { replace?: boolean } = {}): void {
  if (opts.replace) window.history.replaceState(null, '', path);
  else window.history.pushState(null, '', path);
  listeners.forEach((l) => l());
  focusMain();
}

export function useLocation(): string {
  return useSyncExternalStore(subscribe, snapshot, () => '/');
}

export function useRoute(): Route {
  const loc = useLocation();
  const [path = '/', search = ''] = loc.split(/(?=\?)/);
  useEffect(() => {
    const on = (): void => focusMain();
    window.addEventListener('popstate', on);
    return () => window.removeEventListener('popstate', on);
  }, []);
  return parse(path, search);
}

export function Link({
  to,
  children,
  onClick,
  ...rest
}: { to: string; children: ReactNode } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  const handle = (e: MouseEvent<HTMLAnchorElement>): void => {
    onClick?.(e);
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    go(to);
  };
  return (
    <a href={to} onClick={handle} {...rest}>
      {children}
    </a>
  );
}
