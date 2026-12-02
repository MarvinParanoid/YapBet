# ADR-0005: No wallet in the MVP; external wallets for the exit; YapWallet independent

> **Superseded in part by the [YapChain-first architecture](../yapchain-first.md) (M0.5.1, 2026-12-02):** superseded — users' own wallets are used for deposits and withdrawals from the first alpha (YapBet still holds no user keys).

- Status: **Accepted (2026-12-01) — D2 for the MVP, D19**
- Date: 2026-12-01 (M0.3)
- Details: [wallet design](../wallet-design.md)

## Context

Passkeys cannot sign YapChain transactions; browser key storage is evictable and exposed to frontend compromise; accounts cannot rotate keys.

## Decision

No wallet in S0–S1; passkeys only for login. S2 introduces YAP together with external user-controlled wallets (address + memo deposit codes) for deposits and withdrawals; S3 improves that UX. An embedded or wallet-native wallet is S4 research (a possible future alternative, not rejected) and, if ever built, belongs with YapWallet. YapWallet remains an independent product; no roadmap change.

## Consequences

No key-loss support burden in the MVP; users wanting self-custody use YapWallet.
