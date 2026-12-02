# Wallet Design

> **Superseded in part by the [YapChain-first architecture](yapchain-first.md) (M0.5.1, 2026-12-02):** wallets are needed from the first alpha for deposits and withdrawals; YapBet holds no user keys and does not sign in the browser.

Status: **PROPOSED (M0.3)**. Research for I1/I4 and for the self-custody exit of H1
([chain integration](chain-integration.md)). **No wallet is built in the MVP**; no provider is selected; no
cryptographic construction is designed here.

Sources: verified platform facts gathered 2026-12-01 (list in §9; labels [P] primary, [S] secondary,
[U] unverified) and feasibility check F1 (YapChain vectors reproduced with Web Crypto Ed25519 in Node.js).

## 1. YapChain constraints that shape any wallet

- Signatures: pure Ed25519 (RFC 8032) over `"YAPCHAIN/TX/V2\0" ‖ YCS(body)`; the node verifies with libsodium
  strict rules. Addresses derive from the public key. **Accounts cannot rotate keys**: a lost key is a lost
  account; a leaked key means moving funds to a new account (new address, 1 YAP surcharge, new history).
- Every transaction must be encoded in YCS. No JavaScript or WASM encoder exists or is planned (YapChain M2.8.5
  plans a C++23 SDK).
- Tx validity window ≤ 1 h; mempool is memory-only; the signed bytes must be persisted and resubmitted
  identically (SDK requirements R1–R6).

## 2. Five functions that must not be conflated

| Function | What it proves / protects | In YapBet |
|---|---|---|
| **Application authentication** | "this request comes from user U's session" | magic link, passkey (WebAuthn) login; server session |
| **Transaction authorization** | "U wants *this* action" (e.g. withdraw 50 YAP to address X) | server-side check + step-up re-authentication; under H1 the *reserve* signs, so authorization is an application decision |
| **Wallet signing** | "the holder of key K signed tx T" — what the chain checks | only the gateway (reserve, anchor keys) in H1; the user's own wallet only for deposits from their address |
| **Key encryption** | protects a key at rest | keystore (Argon2id + XChaCha20-Poly1305, YapChain format) for gateway keys; for a future embedded wallet a key-encryption key (password- or PRF-derived) |
| **Key recovery** | regaining the *same* key after loss | gateway: offline encrypted backups; users: their wallet's responsibility (YapWallet), or a future embedded-wallet backup |

A passkey login (authentication) is not a wallet. A passkey cannot sign YapChain transactions (§3.2).

## 3. Platform facts

### 3.1 Web Crypto Ed25519

- In the W3C Web Cryptography spec (Ed25519 §25), pure RFC 8032 signing; import/export `raw` (public), `spki`,
  `pkcs8`, `jwk` [P]. Supported by Chrome/Edge 137 (May 2025), Firefox 129 (Aug 2024), Safari 17 (Sep 2023) [S];
  stable in Node.js [S].
- F1: Node's Web Crypto reproduced 4/4 YapChain v2 signatures, account ids and tx ids, also with a
  non-extractable key.
- **Caveats:** a WebKit bug (2023, status in 2026 unconfirmed) reports Safari producing *randomized* Ed25519
  signatures that verify but differ per call [P for the report]; Apple CryptoKit's software `Curve25519.Signing`
  also randomizes [S]. Therefore **never assume re-signing reproduces the same tx bytes or tx_id** — persist
  signed bytes (already required). Web Crypto *verification* rules differ from libsodium strict (spec issue 423)
  [P]; only the chain's verifier matters.
- Non-extractable `CryptoKey`s can be stored in IndexedDB and never exposed to script — **and therefore can never
  be backed up** [P]. A non-extractable key dies with the browser profile.

### 3.2 Passkeys / WebAuthn

- WebAuthn Level 3 is a W3C Recommendation (Aug 2026) [P]. An assertion signs
  `authenticatorData ‖ SHA-256(clientDataJSON)`; the relying party controls only the embedded challenge [P].
  **A passkey cannot produce an Ed25519 signature over YapChain's message format**, even with an EdDSA credential.
  Platform passkeys are effectively P-256 (ES256) [S]. Chains that use passkeys as signers verify the WebAuthn
  envelope on chain with P-256 [S] — for YapChain that would be a new account type and protocol change, which is
  out of scope.
- **PRF extension** (WebAuthn L3 §10.1.4, CTAP2 hmac-secret) returns deterministic 32-byte secrets per
  credential and salt [P]. Support is provider-dependent: Apple (Safari 18+, iOS ≥ 18.4 for reliability), Google
  Password Manager, 1Password, Proton Pass, YubiKey work; Windows Hello only after a 2026 update; Microsoft
  Password Manager, Dashlane, NordPass fail [S, one aggregator]. Stability across synced devices is intended but
  not vendor-guaranteed [U]. **Usable as one unlock factor (key-encryption key), never as the only one.**

### 3.3 Browser storage

- Best-effort storage can be evicted (LRU) under pressure; `navigator.storage.persist()` can exempt it but is
  granted heuristically (silently in Chromium/Safari) [P].
- Safari deletes all script-written storage of a site with no user interaction for 7 days of browser use; home
  screen web apps are exempt [P]. Private browsing storage is deleted at session end [P].
- **Browser storage is a cache, not a vault.** A key that exists only there will eventually be lost by some
  users.

### 3.4 WebAssembly and the planned C++23 SDK

- libsodium has a maintained WASM/JS build (libsodium.js) [S]; Emscripten's Clang supports most C++23 [S].
  Compiling the M2.8.5 SDK's encoding core to WASM is plausible but unverified; the SDK is not designed for it
  (it targets wallet consumers on desktop). An alternative is a small TypeScript YCS encoder validated against
  YapChain's vectors — a re-implementation of the encoding, which M0.1 asked YapBet not to do for the operator;
  for a client wallet it would need YapChain owner agreement.

### 3.5 Code integrity

- SRI covers subresources, not the top-level HTML; CSP and Trusted Types limit XSS but do not stop the origin
  from serving malicious code [P/S]. Signed, store-reviewed browser extensions and native apps give versioned
  releases; Chrome Isolated Web Apps (signed bundles) are limited to enterprise ChromeOS [P].
- Embedded-wallet vendors avoid "key in the page" by holding keys in TEEs/enclaves (Privy, Turnkey) or MPC shares
  (Web3Auth/MetaMask Embedded) [P/S] — i.e. by adding a third party's trust, which is incompatible with
  "no provider selected" and with a solo operator's budget.

### 3.6 Mobile

- iOS Secure Enclave: P-256 only [S]; Android KeyMint v2 adds Ed25519 in TEE on some devices, not StrongBox [S].
  In practice an Ed25519 key on mobile is a software key wrapped by a hardware-held key.

## 4. Wallet options

| Option | Key location | Code integrity | Backup / recovery | Fit |
|---|---|---|---|---|
| **External wallet (YapWallet desktop)** | user's machine, YapChain keystore | signed desktop releases | YapWallet's responsibility | **H1 exit and deposits (S3)** |
| Browser-based embedded wallet | page origin storage (IndexedDB) | weakest: any server or dependency compromise ships key-stealing code | must add encrypted export / PRF wrapping | S4 research only |
| Browser extension | extension storage | store review, versioned | extension-managed | a separate product; not for YapBet |
| Native desktop wallet | OS | signed releases | keystore file | = YapWallet |
| Mobile client | Keychain/Keystore-wrapped software key | app-store signed | platform backup + export | future, separate product |
| WASM reuse of the C++23 SDK | — | — | — | enabler for browser/mobile wallets; not planned |
| Passkey as signer | authenticator | — | provider sync | **not possible** with YapChain v2 |
| Passkey PRF as key-encryption factor | authenticator-derived secret | — | provider sync (uneven) | complement, never sole factor |

## 5. Failure consequences (for any user-controlled key)

| Event | Non-extractable browser key | Encrypted, exportable key (password/PRF) | External wallet (YapWallet) | YapBet H1 play balance |
|---|---|---|---|---|
| Lost device | **funds lost** | recoverable from backup if one exists | depends on user backup | unaffected (login recovery) |
| Lost password | n/a | lost if it was the only factor | depends | unaffected |
| Lost backup (device still fine) | n/a | fine until the device is lost; must re-backup | fine | unaffected |
| Malicious frontend update | can *use* the key (sign transfers) while the page is open | can capture the password/PRF output and exfiltrate the key | unaffected | operator compromise; withdrawals limited by gateway caps and step-up |
| XSS | same as malicious update within the origin | same | unaffected | can act as the user in the app; withdrawals need step-up |
| Compromised dependency (npm supply chain) | same as malicious update | same | unaffected | as XSS on the server side: see threat model |
| Compromised application server | can ship malicious frontend → as above | as above | unaffected | full control of the play ledger; reserve limited to hot-wallet cap |
| Shared computer | next user of the profile can sign | protected by password if locked | — | session expiry, logout |
| Browser storage deleted (Safari 7-day, clearing, private mode) | **funds lost** | lost locally, recoverable from backup | — | unaffected |

**A browser-held key is not automatically a secure non-custodial wallet.** The operator who serves the page can
always serve code that uses or steals the key; "non-custodial" then means only "custody we promise not to
exercise", while adding real loss risks for users.

## 6. Recommended wallet approach

1. **MVP (S0–S1): no wallet.** Points and anchoring need none. Passkeys only as login.
2. **S2 (YAP with exit):** support **external user-controlled wallets** — any wallet that can send a transfer with a memo
   (deposits) and show its address (withdrawals). YapWallet is the expected one. Withdrawal addresses are
   registered with step-up authentication and a cooling-off period, and verified by a small deposit from that
   address with a one-time memo code (no new signing scheme needed).
3. **S3 improves the wallet UX** (payment requests, saved addresses) without changing custody. **S4 (optional
   research):** an embedded wallet only as a *separate, versioned* component, preferably part of
   YapWallet's roadmap (owner decision), with: software Ed25519 key (Web Crypto), wrapped by a key-encryption key
   from a password (Argon2id) and optionally passkey PRF, a **mandatory exportable backup** at onboarding, and a
   YCS encoder agreed with YapChain and validated against its vectors. Not before evidence that users want it.

## 7. YapWallet relationship

| Option | Pros | Cons |
|---|---|---|
| **YapWallet independent first (recommended)** | Follows the existing ecosystem plan (M2.10, desktop, C++23/Qt6, same SDK); key handling stays in a signed native app; YapBet stays a non-wallet app | Mobile/web users without YapWallet cannot exit until a mobile or web wallet exists |
| YapBet as YapWallet's first embedded consumer | Single onboarding; on-chain features for every user | Puts the riskiest component (a web key store) into the product least suited to hold it; needs a browser SDK YapChain does not plan; changes the YapWallet roadmap |

Recommendation: keep YapWallet independent; YapBet integrates **by address only** (withdraw to / deposit from).
Two small requests could later be raised with the YapWallet owner — a payment-request format (address + amount
+ memo) and showing memo codes — but **no YapChain or YapWallet roadmap change is proposed here**.

## 8. Open questions

- Whether YapWallet will support memos in transfers (needed for deposit attribution) — check at M2.10.
- Whether a browser wallet should ever exist in the ecosystem, and who owns it.
- Whether the YapChain owner accepts a non-C++ YCS encoder for clients (vectors as the conformance test).

## 9. Sources (accessed 2026-12-01)

W3C Web Cryptography (ED, 22 Oct 2026) https://w3c.github.io/webcrypto/ · Chrome 137 release notes
https://developer.chrome.com/release-notes/137 · caniuse Ed25519 https://caniuse.com/mdn-api_subtlecrypto_sign_ed25519 ·
WebKit bug 262499 https://bugs.webkit.org/show_bug.cgi?id=262499 · Node.js Web Crypto docs
https://r2.nodejs.org/dist/v26.5.0/docs/api/webcrypto.json · WebAuthn Level 3 https://www.w3.org/TR/webauthn-3/ ·
MDN AuthenticatorAssertionResponse.signature https://developer.mozilla.org/en-US/docs/Web/API/AuthenticatorAssertionResponse/signature ·
MDN WebAuthn extensions https://developer.mozilla.org/en-US/docs/Web/API/Web_Authentication_API/WebAuthn_extensions ·
Chromium pubKeyCredParams guidance https://chromium.googlesource.com/chromium/src/+/cff8ad5/content/browser/webauth/pub_key_cred_params.md ·
Yubico algorithms https://developers.yubico.com/WebAuthn/WebAuthn_Developer_Guide/Algorithms.html ·
Yubico PRF deep dive https://developers.yubico.com/WebAuthn/Concepts/PRF_Extension/CTAP2_HMAC_Secret_Deep_Dive.html ·
Corbado PRF support matrix (aggregator) https://www.corbado.com/blog/passkeys-prf-webauthn ·
Safari 18 release notes https://developer.apple.com/documentation/safari-release-notes/safari-18-release-notes ·
Aptos AIP-66 https://github.com/aptos-foundation/AIPs/blob/main/aips/aip-66.md · Coinbase Smart Wallet
https://github.com/coinbase/smart-wallet · MDN storage quotas and eviction
https://developer.mozilla.org/en-US/docs/Web/API/Storage_API/Storage_quotas_and_eviction_criteria · WebKit storage
policy https://webkit.org/blog/14403/updates-to-storage-policy/ · WebKit ITP home-screen apps
https://webkit.org/blog/11338/cname-cloaking-and-web-privacy/ · libsodium.js https://github.com/jedisct1/libsodium.js ·
libsodium signatures https://doc.libsodium.org/public-key_cryptography/public-key_signatures · Clang C++ status
https://clang.llvm.org/cxx_status · MDN SRI https://developer.mozilla.org/en-US/docs/Web/Security/Subresource_Integrity ·
Chrome Isolated Web Apps https://developer.chrome.com/docs/iwa/introduction · MetaMask browser-passworder
https://github.com/MetaMask/browser-passworder · Privy architecture https://docs.privy.io/security/wallet-infrastructure/architecture ·
Turnkey https://docs.turnkey.com/security/our-approach · MetaMask embedded wallets MPC
https://docs.metamask.io/embedded-wallets/infrastructure/mpc-architecture/ · Apple CryptoKit Secure Enclave
https://developer.apple.com/documentation/cryptokit/secureenclave · Concordium Swift SDK issue
https://github.com/Concordium/concordium-swift-sdk/issues/41 · Android KeyMint https://android.googlesource.com/platform/system/keymint/
