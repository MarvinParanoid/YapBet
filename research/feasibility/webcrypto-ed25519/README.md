# Feasibility check F1 — Web Crypto Ed25519 vs YapChain v2 transaction signatures

M0.3 experiment, not production code. Question: can a browser-standard Ed25519 implementation (W3C Web
Cryptography API, `crypto.subtle`) produce signatures, account ids and transaction ids that YapChain protocol
v2 accepts, without bundling a separate Ed25519 library?

## Method

- Input: YapChain test vectors `test-vectors/tx.json` (`vectors.encode`, 4 cases: transfer, transfer with
  maximum values, burn with memo, claim) at YapChain commit `d56e2d7` (protocol v2, `yapchain-testnet-2`).
  YapChain was only read.
- For each case: import the 32-byte seed as a PKCS#8 Ed25519 key with `crypto.subtle.importKey`, sign
  `"YAPCHAIN/TX/V2\0" || body_bytes` (protocol §4.4, §6.1), derive
  `account_id = SHA-256(u8(len(tag)) || "YAP/addr/v1" || 0x00 || pubkey)` and
  `tx_id = H_tag("YAP/txid/v1", tx_bytes)` (protocol §4.2, §5.3, §6.1), and compare with the vector.
  The signature is also produced with a **non-extractable** key.
- Runtime: Node.js v26.13.1 (its `crypto.subtle` implements the same Web Crypto API as browsers).

```sh
node check.mjs <path-to-YapChain>/test-vectors/tx.json
```

## Result

See `result.txt`: **4/4 vectors reproduced** (signature, account id, tx id; extractable and non-extractable
keys).

## What this shows and does not show

- Shows: Ed25519 signing in Web Crypto is RFC 8032 pure Ed25519 and deterministic, so it reproduces YapChain
  signatures byte for byte; SHA-256 tagged hashes are reproducible with `crypto.subtle.digest`.
- Does not show: browser support matrix (Node only here; see `docs/architecture/wallet-design.md`), YCS
  encoding in JavaScript (the test used the vectors' encoded bodies — a client would still need a YCS encoder,
  from a port or a WebAssembly build of the planned SDK, checked against the same vectors), strict
  verification rules (only the chain verifies), or anything about key storage security.
