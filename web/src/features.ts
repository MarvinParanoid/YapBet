/**
 * Feature flags for surfaces whose contract is not frozen or not built yet. A flagged surface renders a placeholder and
 * performs no API call. The earlier flags (capabilities, leaderboard, exclusions, consentDraft, welcomeGrant) were removed
 * when their contracts froze (CF1 Standalone, CF2 D86, boards, PF-01/02) and were integrated.
 *
 *  receipts   Receipts drawer (account receipts). Standalone issues none (capability `account_receipts` is false), so it is
 *             shown at all only where a deployment reports the capability; the drawer itself is not built yet.
 */
export const features = {
  receipts: false,
} as const;

export type FeatureName = keyof typeof features;
