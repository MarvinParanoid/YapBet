import type { ChallengeBook, ChallengeTerms } from '../domain/challenge';
import type { Resolution, Side, SettlementKind } from '../domain/pool';

export type Lang = 'en' | 'ru';
/** Seed content is bilingual; user-written content is a plain string shown as written. */
export type Text = string | { en: string; ru: string };

export type MemberId = string;

export interface Member {
  id: MemberId;
  name: string;
  /** Optional Russian spelling of a seeded fictional name. */
  nameRu?: string;
  hue: number;
}

export type Visibility = 'open' | 'hidden';

export interface CommunitySettings {
  /** Maximum stake per member per market, in yip. */
  stakeCap: number;
  /** Minimum stake, in yip. */
  minStake: number;
  disputeWindowHours: number;
  allowResolverPositions: boolean;
  defaultVisibility: Visibility;
  allowChallenges: boolean;
}

export interface Community {
  id: string;
  /** Identity colour (hue) for the community badge. */
  hue: number;
  name: Text;
  tagline: Text;
  members: MemberId[];
  admins: MemberId[];
  houseRules: Text[];
  settings: CommunitySettings;
  inviteCode: string;
  createdAt: number;
  /** When each member joined (joining never moves YAP). */
  joinedAt: Record<MemberId, number>;
}

export interface Evidence {
  id: string;
  kind: 'link' | 'image' | 'note';
  label: string;
  url?: string;
  addedBy: MemberId;
  at: number;
  hash: string;
}

export interface ForecastRevision {
  at: number;
  probability: number | null;
  addedStake: number;
}

export interface Prediction {
  seq: number;
  memberId: MemberId;
  side: Side;
  stake: number;
  /** Probability of YES in percent (1–99), or null when not given (optional-probability experiment). */
  probability: number | null;
  placedAt: number;
  reason: string;
  history: ForecastRevision[];
}

export type ReviewerKind = 'named' | 'admin' | 'vote' | 'none';

export interface Dispute {
  by: MemberId;
  at: number;
  reason: string;
  reviewer: { kind: ReviewerKind; memberId: MemberId | null; eligible: MemberId[] };
  votes: Record<MemberId, Resolution>;
  decision: Resolution | null;
  decidedAt: number | null;
}

export interface ResolutionState {
  proposedBy: MemberId;
  proposedAt: number;
  outcome: Resolution;
  evidence: Evidence[];
  eventTime: number | null;
  note: string;
  dispute: Dispute | null;
  finalOutcome: Resolution | null;
  finalAt: number | null;
}

export interface SettlementRecord {
  kind: SettlementKind;
  reason: string;
  outcome: Resolution;
  payouts: Record<MemberId, number>;
  lateRefunds: Record<MemberId, number>;
  scored: boolean;
  at: number;
}

export interface Comment {
  id: string;
  memberId: MemberId;
  at: number;
  /** Seed comments are bilingual; user-written comments are a plain string. */
  text: Text;
}

export interface Market {
  id: string;
  communityId: string;
  question: Text;
  criteria: Text;
  source: Text;
  ambiguity: 'invalid' | 'resolver';
  creatorId: MemberId;
  resolverId: MemberId;
  reviewerId: MemberId | null;
  subjectId: MemberId | null;
  createdAt: number;
  closeAt: number;
  resolveBy: number;
  visibility: Visibility;
  predictions: Prediction[];
  comments: Comment[];
  clarifications: { at: number; text: string }[];
  resolution: ResolutionState | null;
  settlement: SettlementRecord | null;
  cancellation: { by: MemberId; at: number; reason: string } | null;
  rulesHash: string;
  /** Seeded historical markets are summarised on boards but not shown in feeds by default. */
  archived?: boolean;
}

export interface ChallengeProposal {
  by: MemberId;
  at: number;
  outcome: Resolution;
  evidence: Evidence[];
  response: 'pending' | 'confirmed' | 'disagreed';
  respondedAt: number | null;
}

export interface Challenge {
  id: string;
  communityId: string;
  claim: Text;
  criteria: Text;
  terms: ChallengeTerms;
  /** Proposer's own probability for the side they back (optional). */
  proposerProbability: number | null;
  opponentProbability: number | null;
  createdAt: number;
  acceptDeadline: number;
  closeAt: number;
  arbiterId: MemberId | null;
  book: ChallengeBook;
  proposal: ChallengeProposal | null;
  arbiterDecision: Resolution | null;
  settledAt: number | null;
}

export type LedgerKind =
  | 'welcome_grant'
  | 'deposit'
  | 'withdrawal'
  | 'stake'
  | 'stake_add'
  | 'payout'
  | 'refund'
  | 'challenge_stake'
  | 'challenge_release'
  | 'challenge_payout'
  | 'challenge_refund';

/** Simulated YapChain test-network transaction behind a deposit or withdrawal. Nothing is ever sent. */
export interface ChainInfo {
  yapTxId: string;
  cometbftHash: string;
  /** Deposit: the sender; withdrawal: the recipient. */
  address: string;
  /** Network fee in yip (paid by the member's wallet for deposits; deducted for withdrawals). */
  fee: number;
  status: 'sent' | 'final';
  height: number | null;
}

export interface LedgerEntry {
  id: string;
  /** null for wallet entries (grant, deposit, withdrawal): YAP is one balance per member, not per community. */
  communityId: string | null;
  memberId: MemberId;
  at: number;
  /** yip */
  delta: number;
  kind: LedgerKind;
  ref: { type: 'market' | 'challenge' | 'wallet'; id: string };
  chain?: ChainInfo;
}

export interface WalletInfo {
  /** Mock reserve address (demo label, nobody holds its key). */
  reserveAddress: string;
  depositCode: string;
  /** The member's registered withdrawal address. */
  withdrawalAddress: string;
  addressVerified: boolean;
  /** Mock block height of the simulated network, advanced with the prototype clock. */
  height: number;
}

export type LogType =
  | 'community_created'
  | 'member_joined'
  | 'market_published'
  | 'clarification'
  | 'prediction'
  | 'forecast_revised'
  | 'market_closed'
  | 'resolution_proposed'
  | 'evidence_added'
  | 'dispute_opened'
  | 'dispute_decided'
  | 'market_cancelled'
  | 'settlement'
  | 'challenge_created'
  | 'challenge_accepted'
  | 'challenge_voided'
  | 'challenge_settled';

export interface LogEntry {
  index: number;
  communityId: string;
  at: number;
  type: LogType;
  ref: string | null;
  /** Community-scoped pseudonym of the actor, never a name (mock of the HMAC-scoped id). */
  actor: string | null;
  prevHash: string;
  hash: string;
}

export interface Receipt {
  id: string;
  communityId: string;
  marketId: string;
  memberId: MemberId;
  action: 'placed' | 'added' | 'revised';
  side: Side;
  stake: number;
  probability: number | null;
  at: number;
  logIndex: number;
  entryHash: string;
  headHash: string;
  rulesHash: string;
  pseudonym: string;
}

export type ProbabilityMode = 'required' | 'optional' | 'separate';
export type PoolDisplay = 'share' | 'multiplier' | 'both';
export type HiddenTerm = 'hidden_identity' | 'names_hidden' | 'totals_only';
export type VerifyDetail = 'simple' | 'technical';
export type ChallengeAcceptFlow = 'direct' | 'review';
export type Theme = 'system' | 'light' | 'dark';

export interface ProtoSettings {
  lang: Lang;
  pseudoLong: boolean;
  theme: Theme;
  probabilityMode: ProbabilityMode;
  poolDisplay: PoolDisplay;
  hiddenTerm: HiddenTerm;
  verifyDetail: VerifyDetail;
  challengeAccept: ChallengeAcceptFlow;
  latency: boolean;
  failNext: boolean;
  showLoading: boolean;
}

export interface AppState {
  version: number;
  now: number;
  me: MemberId;
  actingAs: MemberId;
  onboarded: boolean;
  members: Record<MemberId, Member>;
  communities: Record<string, Community>;
  /** Invitations the current user holds but has not accepted yet. */
  invitations: string[];
  markets: Record<string, Market>;
  challenges: Record<string, Challenge>;
  ledger: LedgerEntry[];
  log: LogEntry[];
  receipts: Receipt[];
  wallet: WalletInfo;
  seq: number;
  proto: ProtoSettings;
}

export type ErrorCode =
  | 'CLOSED'
  | 'NOT_OPEN'
  | 'BELOW_MIN'
  | 'OVER_CAP'
  | 'INSUFFICIENT'
  | 'OTHER_SIDE'
  | 'NOT_MEMBER'
  | 'RESOLVER_CANNOT_PREDICT'
  | 'PROBABILITY_REQUIRED'
  | 'BAD_PROBABILITY'
  | 'HIDDEN_NEEDS_4'
  | 'PROHIBITED_TOPIC'
  | 'NOT_ELIGIBLE'
  | 'EVIDENCE_REQUIRED'
  | 'NOT_PARTICIPANT'
  | 'TOO_SMALL'
  | 'BAD_AMOUNT'
  | 'EXPIRED'
  | 'NOT_OPPONENT'
  | 'MISSING_FIELDS'
  | 'BAD_DATES'
  | 'ALREADY_DISPUTED'
  | 'WINDOW_OVER'
  | 'NOT_ADMIN'
  | 'SAME_PARTY'
  | 'ALREADY_MEMBER'
  | 'NOT_YET_CLOSED'
  | 'BELOW_MIN_DEPOSIT'
  | 'SIMULATED_FAILURE';
