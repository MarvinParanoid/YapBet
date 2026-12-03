import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { dictFor, type Dict } from '../i18n';
import { reduce, validate, type Action } from './logic';
import { DEFAULT_PROTO, freshUserState, initialState } from './seed';
import type { AppState, ErrorCode, Lang, Text } from './types';
import { tx } from './util';

const STORAGE_KEY = 'yapbet-demo';
const STATE_VERSION = 4;

export interface Toast {
  id: number;
  kind: 'ok' | 'error' | 'info';
  text: string;
}

interface Ctx {
  s: AppState;
  t: Dict;
  lang: Lang;
  tr: (text: Text) => string;
  /** Validates, applies latency/failure simulation, then reduces. Resolves to an error code or null. */
  run: (a: Action, success?: string) => Promise<ErrorCode | null>;
  pending: boolean;
  set: (a: Action) => void;
  /** visitor: first-visit state (welcome screen, default experiments), keeping only language and theme */
  reset: (kind: 'established' | 'fresh' | 'visitor') => void;
  toasts: Toast[];
  toast: (kind: Toast['kind'], text: string) => void;
  dismiss: (id: number) => void;
}

const AppCtx = createContext<Ctx | null>(null);

function load(): AppState {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as AppState;
      if (parsed.version === STATE_VERSION) return { ...parsed, proto: { ...DEFAULT_PROTO, ...parsed.proto } };
    }
  } catch {
    // storage unavailable or corrupt: start from the seed
  }
  return initialState();
}

export function AppProvider({ children, initial }: { children: ReactNode; initial?: AppState }) {
  const [s, setS] = useState<AppState>(() => initial ?? load());
  const ref = useRef(s);
  useEffect(() => {
    ref.current = s;
  }, [s]);
  const [pending, setPending] = useState(false);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastSeq = useRef(0);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(s));
    } catch {
      // ignore: the prototype works without persistence
    }
  }, [s]);

  const t = useMemo(() => dictFor(s.proto.lang, s.proto.pseudoLong), [s.proto.lang, s.proto.pseudoLong]);

  const toast = useCallback((kind: Toast['kind'], text: string) => {
    const id = ++toastSeq.current;
    setToasts((ts) => [...ts.slice(-2), { id, kind, text }]);
    window.setTimeout(() => setToasts((ts) => ts.filter((x) => x.id !== id)), kind === 'error' ? 7000 : 4000);
  }, []);
  const dismiss = useCallback((id: number) => setToasts((ts) => ts.filter((x) => x.id !== id)), []);

  const set = useCallback((a: Action) => setS((cur) => reduce(cur, a)), []);

  const run = useCallback(
    async (a: Action, success?: string): Promise<ErrorCode | null> => {
      const cur = ref.current;
      if (cur.proto.latency) {
        setPending(true);
        await new Promise((r) => window.setTimeout(r, 800));
        setPending(false);
      }
      if (cur.proto.failNext) {
        setS((x) => ({ ...x, proto: { ...x.proto, failNext: false } }));
        toast('error', t.errors.SIMULATED_FAILURE);
        return 'SIMULATED_FAILURE';
      }
      const err = validate(ref.current, a);
      if (err) {
        toast('error', t.errors[err]);
        return err;
      }
      const next = reduce(ref.current, a);
      ref.current = next;
      setS(next);
      if (success) toast('ok', success);
      return null;
    },
    [t, toast],
  );

  const reset = useCallback((kind: 'established' | 'fresh' | 'visitor') => {
    if (kind === 'visitor') {
      setS((cur) => initialState({ ...DEFAULT_PROTO, lang: cur.proto.lang, theme: cur.proto.theme }));
      window.location.hash = '#/welcome';
      return;
    }
    setS((cur) => {
      const proto = { ...cur.proto, failNext: false };
      const next = kind === 'fresh' ? freshUserState(proto) : initialState(proto);
      return { ...next, onboarded: kind === 'established' ? cur.onboarded : false };
    });
    window.location.hash = kind === 'fresh' ? '#/welcome' : '#/';
  }, []);

  const value = useMemo<Ctx>(
    () => ({ s, t, lang: s.proto.lang, tr: (x: Text) => tx(x, s.proto.lang), run, pending, set, reset, toasts, toast, dismiss }),
    [s, t, run, pending, set, reset, toasts, toast, dismiss],
  );
  return <AppCtx.Provider value={value}>{children}</AppCtx.Provider>;
}

export function useApp(): Ctx {
  const c = useContext(AppCtx);
  if (!c) throw new Error('useApp outside provider');
  return c;
}
