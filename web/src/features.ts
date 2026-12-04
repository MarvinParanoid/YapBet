/**
 * Feature flags for screens whose backend contract is NOT frozen yet (owner contract rule). Every flag is false and
 * the matching UI is a placeholder that performs no API call. Flip a flag only when the contract has been accepted
 * and the generated client regenerated from the updated OpenAPI.
 *
 *  capabilities      Standalone /capabilities descriptor (CF1, Stream B): mode-aware rules / technical-view copy.
 *  leaderboard       Community "Board" tab: results and forecasting boards (Stream A, D122 P0).
 *  exclusions        PF-01/PF-02 participant exclusions picker and refusal text (Stream A, D122 P0).
 *  consentDraft      D86 consent-draft revision for markets about a member (CF2).
 *  welcomeGrant      Standalone welcome amount flow (claimWelcomeGrant, Stream B contract).
 *  receipts          Receipts drawer and technical verification views (Stream B contract).
 */
export const features = {
  capabilities: false,
  leaderboard: false,
  exclusions: false,
  consentDraft: false,
  welcomeGrant: false,
  receipts: false,
} as const;

export type FeatureName = keyof typeof features;
