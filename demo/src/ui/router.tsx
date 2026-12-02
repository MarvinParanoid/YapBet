import { useEffect, useState, type AnchorHTMLAttributes, type ReactNode } from 'react';

export type Route =
  | { name: 'welcome' }
  | { name: 'home' }
  | { name: 'join'; code: string }
  | { name: 'community'; cid: string; tab: 'markets' | 'challenges' | 'boards' | 'members' | 'points' | 'settings' }
  | { name: 'market'; cid: string; mid: string; receipt: string | null }
  | { name: 'newMarket'; cid: string }
  | { name: 'newChallenge'; cid: string; opponent: string | null }
  | { name: 'challenge'; cid: string; chid: string }
  | { name: 'activity' }
  | { name: 'profile'; uid: string }
  | { name: 'design' }
  | { name: 'wallet'; view: 'overview' | 'add' | 'withdraw' }
  | { name: 'notFound' };

const TABS = ['markets', 'challenges', 'boards', 'members', 'points', 'settings'] as const;

export function parse(hash: string): Route {
  const [pathPart = '', query = ''] = hash.replace(/^#/, '').split('?');
  const p = pathPart.split('/').filter(Boolean).map(decodeURIComponent);
  const q = new URLSearchParams(query);
  if (p.length === 0) return { name: 'home' };
  const [a, b, c, d, e, f] = p;
  if (a === 'welcome') return { name: 'welcome' };
  if (a === 'design') return { name: 'design' };
  if (a === 'activity') return { name: 'activity' };
  if (a === 'wallet') return { name: 'wallet', view: b === 'add' ? 'add' : b === 'withdraw' ? 'withdraw' : 'overview' };
  if (a === 'join' && b) return { name: 'join', code: b };
  if (a === 'u' && b) return { name: 'profile', uid: b };
  if (a === 'c' && b) {
    if (!c) return { name: 'community', cid: b, tab: 'markets' };
    if ((TABS as readonly string[]).includes(c)) return { name: 'community', cid: b, tab: c as (typeof TABS)[number] };
    if (c === 'm' && d) return { name: 'market', cid: b, mid: d, receipt: e === 'receipt' && f ? f : null };
    if (c === 'new-market') return { name: 'newMarket', cid: b };
    if (c === 'new-challenge') return { name: 'newChallenge', cid: b, opponent: q.get('opponent') };
    if (c === 'ch' && d) return { name: 'challenge', cid: b, chid: d };
  }
  return { name: 'notFound' };
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parse(window.location.hash));
  useEffect(() => {
    const on = (): void => {
      setRoute(parse(window.location.hash));
      // move focus to the main region for screen-reader and keyboard users after navigation
      window.requestAnimationFrame(() => {
        const main = document.getElementById('main');
        main?.focus({ preventScroll: true });
        window.scrollTo({ top: 0 });
      });
    };
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return route;
}

export function go(path: string): void {
  window.location.hash = path;
}

export function Link({ to, children, ...rest }: { to: string; children: ReactNode } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  return (
    <a href={`#${to}`} {...rest}>
      {children}
    </a>
  );
}
