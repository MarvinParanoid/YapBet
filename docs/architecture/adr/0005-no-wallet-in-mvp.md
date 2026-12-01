# ADR-0005: No wallet in the MVP; external wallets for the exit; YapWallet independent

- Status: **Proposed — D2, D19**
- Date: 2026-12-01 (M0.3)
- Details: [wallet design](../wallet-design.md)

## Context

Passkeys cannot sign YapChain transactions; browser key storage is evictable and exposed to frontend compromise; accounts cannot rotate keys.

## Decision

No wallet in S0–S2; passkeys only for login. S3 supports external user-controlled wallets by address and memo deposit codes. An embedded wallet is S4 research and, if ever built, belongs with YapWallet. YapWallet remains an independent product; no roadmap change.

## Consequences

No key-loss support burden in the MVP; users wanting self-custody use YapWallet.
