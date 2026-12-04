import {
  QueryClient,
  QueryCache,
  MutationCache,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
} from '@tanstack/react-query';
import { useRef } from 'react';
import { ApiError, client, newKey, unwrap, unwrapData, withRetry, type Schemas } from './client';

export type Community = Schemas['Community'];
export type Market = Schemas['Market'];
export type Challenge = Schemas['Challenge'];
export type Side = Schemas['Side'];
export type Capabilities = Schemas['Capabilities'];

// --- query client ----------------------------------------------------------------------------------------------
let onSessionLost: () => void = () => {};
export const setSessionLostHandler = (fn: () => void): void => {
  onSessionLost = fn;
};

const lost = (e: unknown): void => {
  if (e instanceof ApiError && e.code === 'NOT_AUTHENTICATED') onSessionLost();
};

export function makeQueryClient(): QueryClient {
  return new QueryClient({
    queryCache: new QueryCache({ onError: lost }),
    mutationCache: new MutationCache({ onError: lost }),
    defaultOptions: {
      queries: {
        staleTime: 15_000,
        refetchOnWindowFocus: true,
        retry: (n, e) => !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 2,
      },
      mutations: { retry: false },
    },
  });
}

export const keys = {
  session: ['session'] as const,
  communities: ['communities'] as const,
  community: (id: string) => ['community', id] as const,
  members: (id: string) => ['members', id] as const,
  markets: (id: string, view: string) => ['markets', id, view] as const,
  market: (id: string) => ['market', id] as const,
  comments: (id: string) => ['comments', id] as const,
  challenges: (id: string, view: string) => ['challenges', id, view] as const,
  challenge: (id: string) => ['challenge', id] as const,
  tasks: ['tasks'] as const,
  notifications: ['notifications'] as const,
  capabilities: ['capabilities'] as const,
  seasons: (cid: string) => ['seasons', cid] as const,
  board: (cid: string, kind: string, season: string) => ['board', cid, kind, season] as const,
  drafts: (mid: string) => ['drafts', mid] as const,
  balance: ['balance'] as const,
  history: ['history'] as const,
};

// --- reads: only operations of the frozen OpenAPI that the foundation screens use ------------------------------
export const useSessionQuery = () =>
  useQuery({
    queryKey: keys.session,
    queryFn: async () => {
      try {
        return await unwrapData(client.GET('/auth/session'));
      } catch (e) {
        if (e instanceof ApiError && e.code === 'NOT_AUTHENTICATED') return null;
        throw e;
      }
    },
    staleTime: 60_000,
    retry: false,
  });

export const useMyCommunities = () =>
  useQuery({
    queryKey: keys.communities,
    queryFn: () => unwrapData(client.GET('/communities', { params: { query: { limit: 100 } } })),
  });

export const useCommunity = (id: string) =>
  useQuery({ queryKey: keys.community(id), queryFn: () => unwrapData(client.GET('/communities/{community_id}', { params: { path: { community_id: id } } })) });

export const useMembers = (id: string) =>
  useQuery({
    queryKey: keys.members(id),
    queryFn: () => unwrapData(client.GET('/communities/{community_id}/members', { params: { path: { community_id: id }, query: { limit: 100 } } })),
  });

type Page<T> = { data: T[]; next_cursor?: string | null };

function useCursorList<T>(key: QueryKey, fetchPage: (cursor: string | undefined) => Promise<Page<T>>, opts: { refetchInterval?: number; enabled?: boolean } = {}) {
  const q = useInfiniteQuery({
    queryKey: key,
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) => fetchPage(pageParam),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: opts.refetchInterval,
    enabled: opts.enabled,
  });
  return { ...q, items: q.data?.pages.flatMap((p) => p.data) ?? [] };
}

export type MarketView = 'OPEN' | 'CLOSING_SOON' | 'BEING_RESOLVED' | 'RESOLVED' | 'MINE' | 'PENDING_CONSENT';
export const useMarkets = (cid: string, view: MarketView) =>
  useCursorList(keys.markets(cid, view), (cursor) =>
    unwrap(client.GET('/communities/{community_id}/markets', { params: { path: { community_id: cid }, query: { view, cursor, limit: 20 } } })),
  );

export type ChallengeView = 'ACTIVE' | 'ENDED' | 'MINE';
export const useChallenges = (cid: string, view: ChallengeView) =>
  useCursorList(keys.challenges(cid, view), (cursor) =>
    unwrap(client.GET('/communities/{community_id}/challenges', { params: { path: { community_id: cid }, query: { view, cursor, limit: 20 } } })),
  );

/** Items in OPEN / PROPOSED / DISPUTED refetch every 30 s while visible (frontend-integration §6.4). */
const LIVE = new Set(['OPEN', 'PROPOSED', 'DISPUTED', 'CLOSED']);
export const useMarket = (id: string) =>
  useQuery({
    queryKey: keys.market(id),
    queryFn: () => unwrapData(client.GET('/markets/{market_id}', { params: { path: { market_id: id } } })),
    refetchInterval: (q) => (q.state.data && LIVE.has(q.state.data.status) ? 30_000 : false),
  });

export const useChallenge = (id: string) =>
  useQuery({
    queryKey: keys.challenge(id),
    queryFn: () => unwrapData(client.GET('/challenges/{challenge_id}', { params: { path: { challenge_id: id } } })),
    refetchInterval: (q) => (q.state.data && LIVE.has(q.state.data.status) ? 30_000 : false),
  });

export const useQuote = (marketId: string, side: Side, stake: string | null) =>
  useQuery({
    queryKey: ['quote', marketId, side, stake],
    enabled: stake !== null,
    queryFn: () => unwrapData(client.GET('/markets/{market_id}/quote', { params: { path: { market_id: marketId }, query: { side, stake: stake as string } } })),
    staleTime: 5_000,
  });

export const useChallengeQuote = (id: string, amount: string | null) =>
  useQuery({
    queryKey: ['challenge-quote', id, amount],
    enabled: amount !== null,
    queryFn: () => unwrapData(client.GET('/challenges/{challenge_id}/quote', { params: { path: { challenge_id: id }, query: { amount: amount as string } } })),
    staleTime: 5_000,
  });

export const useComments = (marketId: string) =>
  useCursorList(keys.comments(marketId), (cursor) =>
    unwrap(client.GET('/markets/{market_id}/comments', { params: { path: { market_id: marketId }, query: { cursor, limit: 50 } } })),
  );

export const useTasks = (enabled = true) =>
  useCursorList(keys.tasks, (cursor) => unwrap(client.GET('/users/me/tasks', { params: { query: { cursor, limit: 50 } } })), { refetchInterval: 60_000, enabled });

export const useNotifications = (enabled = true) =>
  useCursorList(keys.notifications, (cursor) => unwrap(client.GET('/users/me/notifications', { params: { query: { cursor, limit: 50 } } })), { refetchInterval: 60_000, enabled });

export const useBalance = () => useQuery({ queryKey: keys.balance, queryFn: () => unwrapData(client.GET('/users/me/wallet')) });

export const useHistory = () =>
  useCursorList(keys.history, (cursor) => unwrap(client.GET('/users/me/wallet/history', { params: { query: { cursor, limit: 50 } } })));

// --- CF1 Standalone: the public capabilities descriptor drives what the UI offers (standalone-contract §5, §6) ----------
/** Public, cacheable (max-age 300 s). Clients branch on this, never on a mode string and never by trying a chain operation. */
export const useCapabilities = () =>
  useQuery({ queryKey: keys.capabilities, queryFn: () => unwrapData(client.GET('/capabilities')), staleTime: 300_000, retry: 1 });

/** One capability flag; `undefined` until the descriptor is loaded (callers then show nothing rather than guess). */
export const useCapability = (name: keyof Capabilities['capabilities']): boolean | undefined => useCapabilities().data?.capabilities[name];

// --- leaderboards (D122 P0): read-only, computed on read ---------------------------------------------------------
export const useSeasons = (cid: string) =>
  useQuery({ queryKey: keys.seasons(cid), queryFn: () => unwrapData(client.GET('/communities/{community_id}/seasons', { params: { path: { community_id: cid } } })) });

export const useResultsBoard = (cid: string, season: string | undefined, enabled: boolean) =>
  useQuery({
    queryKey: keys.board(cid, 'results', season ?? 'current'),
    enabled,
    queryFn: () => unwrapData(client.GET('/communities/{community_id}/leaderboards/results', { params: { path: { community_id: cid }, query: season ? { season } : {} } })),
  });

export const useForecastingBoard = (cid: string, season: string | undefined, enabled: boolean) =>
  useQuery({
    queryKey: keys.board(cid, 'forecasting', season ?? 'current'),
    enabled,
    queryFn: () => unwrapData(client.GET('/communities/{community_id}/leaderboards/forecasting', { params: { path: { community_id: cid }, query: season ? { season } : {} } })),
  });

// --- D86 consent drafts (CF2) ------------------------------------------------------------------------------------
export const useDraftRevisions = (mid: string, enabled: boolean) =>
  useQuery({ queryKey: keys.drafts(mid), enabled, queryFn: () => unwrapData(client.GET('/markets/{market_id}/draft-revisions', { params: { path: { market_id: mid } } })) });

// --- writes ---------------------------------------------------------------------------------------------------
/**
 * One Idempotency-Key per user intent (frontend-integration §6.2): created on the first submit, re-used for retries
 * and for "Check again" after an unknown outcome, replaced when the payload fingerprint changes or after success.
 */
export function useAction<V, R>(opts: {
  run: (vars: V, key: string) => Promise<R>;
  fingerprint?: (v: V) => string;
  invalidate?: (vars: V, result: R) => QueryKey[];
  onSuccess?: (result: R, vars: V) => void;
}) {
  const qc = useQueryClient();
  const held = useRef<{ fp: string; key: string } | null>(null);
  return useMutation<R, ApiError, V>({
    mutationFn: (vars) => {
      const fp = opts.fingerprint ? opts.fingerprint(vars) : JSON.stringify(vars);
      if (!held.current || held.current.fp !== fp) held.current = { fp, key: newKey() };
      const key = held.current.key;
      return withRetry(() => opts.run(vars, key));
    },
    onSuccess: async (result, vars) => {
      held.current = null;
      for (const k of opts.invalidate?.(vars, result) ?? []) await qc.invalidateQueries({ queryKey: k });
      opts.onSuccess?.(result, vars);
    },
    onError: (e) => {
      if (!e.isUnknownOutcome) held.current = null;
    },
  });
}

const H = (key: string) => ({ 'Idempotency-Key': key });

export const useCreateCommunity = () =>
  useAction({
    run: (v: Schemas['CreateCommunityRequest'], key) => unwrapData(client.POST('/communities', { params: { header: H(key) }, body: v })),
    invalidate: () => [keys.communities],
  });

export const usePlacePrediction = (marketId: string) =>
  useAction({
    run: (v: Schemas['PlacePredictionRequest'], key) =>
      unwrapData(client.POST('/markets/{market_id}/predictions', { params: { path: { market_id: marketId }, header: H(key) }, body: v })),
    invalidate: () => [keys.market(marketId), keys.balance, keys.history, keys.tasks, ['quote', marketId]],
  });

export const useCreateMarket = (cid: string) =>
  useAction({
    run: async (v: Schemas['CreateMarketRequest'], key) => {
      const r = await unwrap(client.POST('/communities/{community_id}/markets', { params: { path: { community_id: cid }, header: H(key) }, body: v }));
      return r.data as Schemas['Market'] | Schemas['ReviewRequest'];
    },
    invalidate: () => [['markets', cid], keys.tasks],
  });

export const useCreateChallenge = (cid: string) =>
  useAction({
    run: async (v: Schemas['CreateChallengeRequest'], key) => {
      const r = await unwrap(client.POST('/communities/{community_id}/challenges', { params: { path: { community_id: cid }, header: H(key) }, body: v }));
      return r.data as Schemas['Challenge'] | Schemas['ReviewRequest'];
    },
    invalidate: () => [['challenges', cid], keys.balance, keys.tasks],
  });

export const useAcceptChallenge = (id: string) =>
  useAction({
    run: (v: Schemas['AcceptChallengeRequest'], key) =>
      unwrapData(client.POST('/challenges/{challenge_id}/acceptance', { params: { path: { challenge_id: id }, header: H(key) }, body: v })),
    invalidate: () => [keys.challenge(id), keys.balance, keys.history, keys.tasks, ['challenge-quote', id]],
  });

export const useChallengeSimple = (id: string, op: 'decline' | 'withdraw') =>
  useAction({
    run: (_v: void, key) =>
      op === 'decline'
        ? unwrapData(client.POST('/challenges/{challenge_id}/decline', { params: { path: { challenge_id: id }, header: H(key) } }))
        : unwrapData(client.POST('/challenges/{challenge_id}/withdrawal', { params: { path: { challenge_id: id }, header: H(key) } })),
    invalidate: () => [keys.challenge(id), keys.balance, keys.tasks],
  });

export const usePostComment = (marketId: string) =>
  useAction({
    run: (v: Schemas['CommentRequest'], key) => unwrapData(client.POST('/markets/{market_id}/comments', { params: { path: { market_id: marketId }, header: H(key) }, body: v })),
    invalidate: () => [keys.comments(marketId)],
  });

export const useProposeResolution = (marketId: string) =>
  useAction({
    run: (v: Schemas['ProposeResolutionRequest'], key) =>
      unwrapData(client.POST('/markets/{market_id}/resolution', { params: { path: { market_id: marketId }, header: H(key) }, body: v })),
    invalidate: () => [keys.market(marketId), keys.tasks],
  });

export const useCreateInvitation = (cid: string) =>
  useAction({
    run: (v: Schemas['CreateInvitationRequest'], key) =>
      unwrapData(client.POST('/communities/{community_id}/invitations', { params: { path: { community_id: cid }, header: H(key) }, body: v })),
  });

export const useMarkNotificationsRead = () =>
  useAction({
    run: (v: Schemas['MarkNotificationsReadRequest'], key) => unwrapData(client.POST('/users/me/notifications/read', { params: { header: H(key) }, body: v })),
    invalidate: () => [keys.notifications],
  });

export const useActivity = (cid: string) =>
  useCursorList(['activity', cid], (cursor) =>
    unwrap(client.GET('/communities/{community_id}/activity', { params: { path: { community_id: cid }, query: { cursor, limit: 30 } } })),
  );

/** D86: the creator revises the wording of a draft before the subject consents; the answer is the Market with its new `consent_draft`. */
export const useReviseDraft = (marketId: string) => {
  const qc = useQueryClient();
  return useAction({
    run: async (v: Schemas['ReviseDraftRequest'], key) => {
      const r = await unwrapData(client.POST('/markets/{market_id}/draft-revisions', { params: { path: { market_id: marketId }, header: H(key) }, body: v }));
      return r as Schemas['Market'];
    },
    invalidate: () => [keys.drafts(marketId), keys.tasks],
    onSuccess: (m) => qc.setQueryData(keys.market(marketId), m),
  });
};

/** claimWelcomeGrant: a refused grant that is `claimable` is claimed again (works in Standalone, no account receipt). */
export const useClaimWelcomeGrant = () =>
  useAction({
    run: (_v: void, key) => unwrapData(client.POST('/users/me/wallet/welcome-grant/claim', { params: { header: H(key) } })),
    invalidate: () => [keys.balance, keys.history, keys.notifications],
  });
