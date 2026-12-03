# Canonical Receipt and Log Formats

Status: **DRAFT (M0.5.1, YapChain-first)**. Normative for the first testnet alpha. Turns the accepted direction of
[verifiable markets](../architecture/verifiable-markets.md) (commitments C1–C7, tagged hashing, JCS, Ed25519) and of
[YapChain-first](../architecture/yapchain-first.md) (§5.5 reserve reports, §6 anchors, §6.1 D46 names-hidden
metadata) into exact byte-level formats, JSON Schemas ([`schemas/`](schemas/)), test vectors
([`vectors/crypto/`](vectors/crypto/)) and two independent verifiers ([`tools/`](tools/)). Enum names follow the
[spec conventions](README.md#enumerations-single-source-of-truth).

M0.5.1 changes in one paragraph: every amount is native testnet YAP in **yip** (1 YAP = 10⁶ yip), still a decimal
string; the points allowance and every issuance concept are gone; names-hidden trees are padded and hash-sorted
(§7.1, D46); deposits, grants and withdrawals are per-user **account receipts** (§5.11), never community-log
entries; daily **anchors** publish one root over all community heads on YapChain (§5.12); daily **reserve reports**
and member **balance statements** (§5.13) state the operator's reserve and liability claims.

Only established constructions are used: JSON (RFC 8259) canonicalised by JCS (RFC 8785), SHA-256 (FIPS 180-4),
HMAC-SHA-256 (RFC 2104), Ed25519 (RFC 8032), Merkle trees and inclusion proofs as in RFC 9162 §2.1, and a hash chain
with signed heads. Nothing here is a new cryptographic primitive. **A valid receipt, log, proof, anchor or reserve
report shows what the operator signed and committed to (and, for anchors, that a commitment reached YapChain no
later than a block time); it does not show that an event happened, that the log or a liability list is complete,
that the operator is honest, or that the operator is solvent** (§11).

## 1. Scope and conformance

| Role | Obligations |
|---|---|
| **Producer** (the YapBet server) | emits records exactly in the formats below; normalises user text to NFC before committing it; appends log entries in the same transaction as the state change ([state machines §1](domain-state-machines.md#1-principles)); signs heads and receipts with the active key; never signs with a retired key |
| **Verifier** (the open verification tool, the SPA's optional checks, a member's script) | parses strictly (§2.6), rejects any deviation with the error codes of §12, follows the procedures of §10 in the stated order, and reports what it could not check |
| **Test vectors** | every producer and verifier implementation MUST reproduce all positive vectors byte for byte and reject every negative vector with exactly the expected code ([vectors README](vectors/crypto/README.md)) |

The API carries signed objects as an opaque `record` plus `key_id` and `signature` ([API contract](api.md)); this
document defines what is inside.

## 2. Canonical encoding

### 2.1 Value profile

Every record is a JSON object (RFC 8259) restricted to **objects, arrays, strings, `true`, `false` and `null`**.
JSON numbers are not used anywhere: every integer is a decimal string. A verifier MUST reject a number token
(`E_JSON_NUMBER`), so JCS number serialisation (RFC 8785 §3.2.2.3) never applies and money never passes through
IEEE 754 doubles.

| Format | Encoding | Pattern / rule |
|---|---|---|
| `uint` | decimal string, no sign, no leading zeros | `^(0\|[1-9][0-9]{0,18})$` and value ≤ 2⁶³ − 1 |
| `probability` | integer percent for `YES` | `^[1-9][0-9]?$` (1…99) |
| `uuid` | UUID text form, lower case | `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$` |
| `timestamp` | UTC, exactly 6 fractional digits, `Z` | `YYYY-MM-DDTHH:MM:SS.ffffffZ`, a valid calendar time. Fixed width, so string order = time order; matches the database's microsecond `timestamptz` |
| `hash` | 32 bytes, lower-case hex | `^[0-9a-f]{64}$` |
| `signature` | 64 bytes, lower-case hex | `^[0-9a-f]{128}$` |
| `member_id` (`cmid`, `pmid`) | §3.2 | `^[a-z2-7]{26}$` |
| `operator_id` | deployment name | `^[a-z0-9][a-z0-9-]{0,31}$` (e.g. `yapbet-alpha`) |
| `language` | ISO 639-1 | `^[a-z]{2}$` |
| `code` | upper-case code | `^[A-Z][A-Z0-9_]{0,39}$` |
| `text` | user or system text | NFC, 1…4 000 Unicode scalar values |
| `amount` | a `uint` in **yip** | every stake, payout, balance, fee and reserve figure; 1 YAP = 1 000 000 yip; YAP never appears as a unit in a record |
| `int` | signed decimal string | `^(0\|-?[1-9][0-9]{0,18})$`, \|value\| ≤ 2⁶³ − 1 (only `operator_equity`, §5.13) |
| `account` | §3.2 | `^[a-z2-7]{26}$` |
| `chain_id` | YapChain chain id | `^[a-z0-9][a-z0-9-]{0,31}$` (e.g. `yapchain-testnet-2`) |
| `address` | YapChain account address, canonical form | lower-case Bech32m (BIP-350) per YapChain protocol §5.3: HRP `tyap` (every chain id until YapChain defines the mainnet one, whose HRP is `yap`), separator `1`, version character `q` (0), 52 data characters encoding the 32-byte `account_id`, zero padding bits, 6-character checksum with constant `0x2bc830a3`; 64 characters. Upper case, Bech32 (constant 1), another HRP, version or length → `E_BAD_VALUE` |
| `hex_bytes` | byte string | lower-case hex, even length, ≤ 1 024 bytes (YapChain memos) |
| `tx_id` | `hash` | YapChain `tx_id = H_tag("YAP/txid/v1", tx_bytes)` (protocol §6.1), lower-case hex — **not** the CometBFT transaction hash |
| enums | upper-case names | exactly the [conventions](README.md#enumerations-single-source-of-truth) plus the format enums defined here |

All bytes (hashes, keys, signatures, salts) use lower-case hex; one encoding everywhere keeps verifiers simple
(decision CF-3, §15).

### 2.2 Text

- Strings MUST consist of Unicode scalar values (no unpaired surrogates, `E_INVALID_UNICODE`) and MUST be in
  Normalization Form C (`E_NOT_NFC`); this applies to member names (object keys) too.
- The server normalises user input to NFC **before** storing it, so the stored text, the committed text and the
  displayed text are the same. Verifiers **reject** non-NFC input instead of normalising it: normalising would make
  two different byte strings verify against one signature.
- Free text never appears in log payloads (§6.7); it appears only in documents (rules, clarifications, challenge
  terms) that are committed by salted hashes.

### 2.3 Objects

- Each record type has a **fixed set of fields, all required**. An absent value is `null`; omitting a field is an
  error (`E_MISSING_FIELD`). There are no optional fields, so "unknown field" is a simple set comparison.
- Unknown fields are rejected (`E_UNKNOWN_FIELD`). A verifier never ignores data it cannot interpret.
- Duplicate member names are rejected at parse time (`E_DUPLICATE_KEY`).
- Field order in transmitted JSON is irrelevant; JCS fixes it.
- Every top-level record carries `schema` (`yapbet.<name>/<version>`, e.g. `yapbet.receipt/1`). A verifier checks it
  against the schema it expects (`E_SCHEMA_MISMATCH`); it never chooses the type from the record alone.

### 2.4 JCS profile

The canonical bytes of a value are `JCS(value)` per RFC 8785. Because the profile has no numbers, JCS reduces to:
UTF-8 output; no whitespace; object members sorted by their names compared as **sequences of UTF-16 code units**
(not code points: `U+FF61` sorts after `U+1F600`, vector `ENC-01`); strings serialised as ECMAScript
`JSON.stringify` does (escape `"` and `\`, `\b \t \n \f \r`, other controls below U+0020 as `\u00xx` with lower-case
hex, everything else literal). Any RFC 8785 implementation produces the same bytes; the Node verifier implements
the restricted case in 10 lines.

### 2.5 Schema versions

A schema id `yapbet.<name>/<n>` names one exact field set and meaning. Any change of fields or semantics creates
`<n+1>` and, with it, a new hash tag (§4.2), so old and new records can never be confused. Verifiers keep
supporting every version that may appear in retained logs; records are never rewritten to a new version.

### 2.6 Strict parsing

Verifiers parse received JSON text with a parser that (1) rejects duplicate member names, (2) rejects number tokens,
(3) keeps escaped unpaired surrogates visible so they can be rejected, and (4) rejects trailing data. The profile
checks (no numbers, valid Unicode, NFC) then run over the parsed value, then the schema checks (§2.3), then the
procedure-specific checks (§10).

## 3. Identifiers and keys

### 3.1 Internal identifiers

Communities, markets, challenges, predictions, disputes, receipts, invitations, cases, deposits, grants and
withdrawals have UUIDv7 primary keys (text form §2.1). `user_id` never appears in any record of this document.

### 3.2 Member identifiers (`cmid`, `pmid`)

| Id | Exact construction |
|---|---|
| `cmid` | `base32(HMAC-SHA-256(k_member, "yapbet/v1/cmid" ‖ uuid16(community_id) ‖ uuid16(user_id))[0..16))` |
| `pmid` | `base32(HMAC-SHA-256(k_member, "yapbet/v1/pmid" ‖ uuid16(market_id) ‖ uuid16(user_id))[0..16))` |
| `account` | `base32(HMAC-SHA-256(k_member, "yapbet/v1/acct" ‖ uuid16(user_id))[0..16))` |

- `"yapbet/v1/cmid"`, `"yapbet/v1/pmid"`, `"yapbet/v1/acct"`: the 14 ASCII bytes, no terminator. `uuid16(x)`: the 16 bytes of the UUID
  in network order (the hex digits of the text form). All parts have fixed lengths, so the concatenation is
  unambiguous (this is the README construction with its encoding made exact).
- The 32-byte HMAC output is truncated to its first **16 bytes** (128 bits) and encoded as RFC 4648 base32, lower
  case, without padding: **26 characters**. 128 bits make accidental collisions within a community or market
  negligible and keep ids readable (decision CF-4).
- `k_member` is a 256-bit secret ([auth §9.1](auth-and-security.md#91-secret-inventory-and-storage)); it is never
  exported. Rotation (SEC-K3) changes the ids derived afterwards; the label stays `v1` because the *derivation* did
  not change. After such a rotation a member has two `cmid`s in one community and receives one export bundle per
  `cmid` (§9).
- `cmid` appears in Open-market leaves, membership, role, resolution and dispute entries. `pmid` replaces it for
  **participants** of a `NAMES_HIDDEN` market: in their prediction leaves, payout lines and as dispute claimants.
- `account` names the user in **account records only** (account receipts §5.11, balance lines §5.13). It is
  stable across communities, because balances are per user, and it never appears in a community log, an export
  bundle (§9) or anything another member receives: every account record is delivered to its own user only. It is
  not a YapChain address and is not derivable from one.
- The displayed label "Participant *n*" uses a **random** six-digit `n` (D70) assigned and stored at the member's
  first prediction, zero-stake forecast or comment in the market ([privacy requirements](privacy-requirements.md));
  `n` is not derived from `pmid` and appears in no canonical record (so the change from 1…99 changes no format).
- Vectors: `encoding.json` `ID-*` (TEST-ONLY `k_member`); YapChain addresses `ADDR-*` (including YapChain's own
  `address.json` vector).

### 3.3 Operator id

`operator_id` names one deployment (`yapbet-alpha`; vectors use `yapbet-test`). It binds operator-scoped records
(key rotations, key sets, audit heads), which belong to no community. Staging and production MUST use different
`operator_id`s and different keys.

### 3.4 Signing keys and key ids

- **One log-signing key** (Ed25519, RFC 8032) per deployment signs **every** YapBet record that is signed: heads,
  prediction/vote/challenge receipts, key sets, audit heads, key rotations, account receipts, anchor records,
  reserve reports (and therefore the report inside every balance statement) and address publications (decision
  CF-6). Its `purpose = LOG_SIGNING` covers all of them; there is no second YapBet signing key. It is **not a
  YapChain key**: it never signs a YapChain transaction, controls no address and holds no YAP. The anchor `Burn` is signed by the gateway's anchor-address
  key and reserve transactions by the reserve keys ([YapChain-first §5.1](../architecture/yapchain-first.md#51-boundary));
  an anchor record binds the two by naming `anchor_address` (§5.12). Storage and escrow:
  [auth §9.1](auth-and-security.md#91-secret-inventory-and-storage) (SEC-K1, SEC-K4, SEC-K5).
- `key_id = hex(H("YAPBET/v1/key-id", 0x00 ‖ public_key))`, where `0x00` is the algorithm byte for Ed25519 and
  `public_key` the 32-byte RFC 8032 encoding (the YapChain `YAP/addr/v1` pattern). Full 32 bytes, 64 hex
  characters.
- **Signing-key record** (element of the key set, §3.7):

| Field | Format | Meaning |
|---|---|---|
| `key_id` | hash | as above |
| `algorithm` | `ED25519` | the only value in version 1 |
| `public_key` | hash (32 bytes hex) | RFC 8032 public key |
| `purpose` | `LOG_SIGNING` | the only value in version 1 |
| `status` | `ACTIVE`, `RETIRED`, `COMPROMISED` | as of the key set's `issued_at` |
| `activated_at` | timestamp | first instant the key may sign (root key: deployment start; others: the rotation's `effective_at`) |
| `retired_at` | timestamp or null | `effective_at` of the rotation that replaced it |
| `compromised_since` | timestamp or null | earliest suspected compromise (only for `COMPROMISED`) |
| `introduced_by` | hash or null | hash of the rotation statement that introduced the key (null for the root key) |

A key **may sign an object stamped with time `t`** (receipt `issued_at`, head `signed_at`, key set `issued_at`)
iff `activated_at ≤ t`, `t < retired_at` (if set) and `t < compromised_since` (if set). Verifiers report
`E_KEY_NOT_ACTIVE`, `E_KEY_ROTATED_OUT`, `E_KEY_COMPROMISED` respectively.

### 3.5 Key rotation

A rotation is a **key-rotation statement** (`yapbet.key-rotation/1`) signed by **both** keys:

| Field | Format | Meaning |
|---|---|---|
| `schema` | `yapbet.key-rotation/1` | |
| `operator_id` | operator_id | deployment |
| `old_key_id` | hash | currently active key |
| `new_key_id` | hash | `key_id` of `new_public_key` |
| `new_public_key` | hash | new Ed25519 public key |
| `reason` | `ROUTINE`, `COMPROMISE` | |
| `effective_at` | timestamp | from this instant only the new key signs |
| `compromised_since` | timestamp or null | non-null iff `reason = COMPROMISE`; `old.activated_at ≤ compromised_since ≤ effective_at` |

The statement travels as the payload of a **`KEY_ROTATED` log entry**:
`{rotation, old_key_signature, new_key_signature}` where each signature is made over the statement's record hash
(§4.4) with the signer's own `key_id` in the signed bytes. The old-key signature authorises the change; the
new-key signature proves possession of the new private key, so nobody can announce a key they do not hold.

Procedure (routine, planned every 12 months, [auth §9.1](auth-and-security.md#91-secret-inventory-and-storage)):

1. Generate the new key; build and double-sign the statement with `effective_at` = the switch time.
2. At `effective_at` the server switches signing to the new key; in each community the **next** log append is a
   `KEY_ROTATED` entry carrying the same statement (`logged_at ≥ effective_at`), followed by its head signed with the
   new key. Communities without activity receive the entry from the daily `signed_heads` job.
3. Publish the new key set (§3.7), signed by the new key.

Rules for verifiers: the old key MUST NOT have signed any object with time ≥ `effective_at`; in a community log,
every head with `index ≥` the index of the `KEY_ROTATED` entry MUST be signed by the new key (or a successor),
whatever its `signed_at` (vectors `LOG-N08`, `LOG-N09`). Objects signed by the old key before `effective_at` keep
verifying forever (old receipts stay valid). A chain of rotations is verified from a pinned root key (§10.5);
two different statements for the same `old_key_id` are evidence of compromise and the second is rejected
(`E_ROTATION_INVALID`).

### 3.6 Compromise and loss

| Event | Procedure | What remains trustworthy |
|---|---|---|
| **Suspected compromise** of the signing key | (1) freeze settlement ([operations](deployment-and-operations.md)); (2) generate a new key; (3) issue a rotation with `reason = COMPROMISE` and `compromised_since` = the earliest suspected time; (4) append `KEY_ROTATED` and an `OPERATOR_NOTICE` of kind `KEY_COMPROMISE` (`reference_hash` = rotation hash) to every community log; (5) publish the key set with the old key `COMPROMISED`; (6) announce the new key id out of band (in-app banner, email, status page) so members can re-pin; (7) the server MAY re-sign the latest head of each community with the new key (same `index` and `entry_hash`, so it is not equivocation) | objects signed by the old key with time < `compromised_since`; but the attacker can **backdate** (choose any `t`), so only objects a member obtained **before** the compromise was announced are reliable evidence (§11) |
| Attacker also publishes a rotation | the old key can sign a competing statement | two statements for one `old_key_id` → verifiers reject the later one; members must rely on the out-of-band announcement |
| **Key loss** (no compromise) | a rotation cannot be signed; the operator publishes a new root key out of band and an `OPERATOR_NOTICE` signed (via heads) by the new key | old objects keep verifying under the old public key; the new key has **no cryptographic link** to the old one; members must re-pin manually |

### 3.7 Published key set

`GET /.well-known/yapbet/keys.json` (unauthenticated) returns a signed envelope (§4.5); the API operation
`getVerificationKeys` (`GET /api/v1/verification/keys`, [API contract](api.md)) returns the same envelope in `data`.
Its record is:

| Field | Format |
|---|---|
| `schema` | `yapbet.key-set/1` |
| `operator_id` | operator_id |
| `issued_at` | timestamp |
| `keys` | array of signing-key records (§3.4), oldest first |

It is signed by the key that is `ACTIVE` at `issued_at`. A verifier checks it against the rotation chain it derived
(§10.5): every key activated by `issued_at` must be listed with matching fields (`E_KEYSET_MISMATCH`), so a key set
cannot hide a retirement or a compromise. **Bootstrap:** the first key is pinned trust-on-first-use from the key
set over TLS; the SPA shows the active `key_id` (first 16 hex characters grouped) in community settings so members
can compare it with each other and with the operator's announcements (decision CF-11).

## 4. Hashing, signatures and envelopes

### 4.1 Tagged hash

`H(tag, msg) = SHA-256(u8(len(tag)) ‖ tag ‖ msg)`, with `tag` an ASCII string of 1…255 bytes. This is the M0.3
construction and the YapChain protocol's tagged hash; the length prefix makes `(tag, msg)` uniquely decodable, so a
hash computed for one structure can never equal the hash of another structure with a different tag (barring a
SHA-256 collision). Web Crypto reproduces it ([feasibility check F1](../../research/feasibility/webcrypto-ed25519/README.md)).
Alternative considered: BIP-340 style `SHA-256(SHA-256(tag) ‖ SHA-256(tag) ‖ msg)` — the same separation with a
precomputable prefix; no benefit at YapBet's volumes and a needless divergence from YapChain (decision CF-2).

### 4.2 Tags

One tag per structure, versioned. For records the tag is **derived from the schema id**:
`schema "yapbet.<name>/<n>"` → `tag "YAPBET/v<n>/<name>"`. A verifier derives the tag from the schema it expects.

| Tag | Hashes | Result name |
|---|---|---|
| `YAPBET/v1/policy` | community policy (§5.10) | `policy_hash` |
| `YAPBET/v1/rules` | market rules C1 | `rules_hash` |
| `YAPBET/v1/clarification` | clarification C1′ | `clarification_hash` |
| `YAPBET/v1/prediction-leaf` | prediction leaf C2 | `leaf_hash` (Merkle item, §7) |
| `YAPBET/v1/receipt` | receipt record | signed (§4.4) |
| `YAPBET/v1/prediction-set` | checkpoint C3 | `checkpoint_hash` |
| `YAPBET/v1/set-totals` | opening of a hidden C3 totals commitment | `totals_commitment` |
| `YAPBET/v1/resolution` | resolution C4 | `resolution_hash` |
| `YAPBET/v1/settlement` | settlement C5 | — (inside the log) |
| `YAPBET/v1/settlement-totals` | opening of a hidden C5 totals commitment | `totals_commitment` |
| `YAPBET/v1/payout-line` | payout line | Merkle item |
| `YAPBET/v1/vote` | dispute vote | Merkle item |
| `YAPBET/v1/evidence` | evidence or claim descriptor | `evidence_hashes[]`, `claim_hash` |
| `YAPBET/v1/challenge-terms` | challenge terms | `terms_hash` |
| `YAPBET/v1/settlement-input` | `checkpoint_hash ‖ resolution_hash` (not a record; M1.3, §5.6a) | `settlement.input_commitment` of a market |
| `YAPBET/v1/challenge-settlement-input` | `terms_hash ‖ entry_hash` (not a record; M1.3, §5.8a) | `settlement.input_commitment` of a challenge |
| `YAPBET/v1/log-entry` | log entry header | `entry_hash` |
| `YAPBET/v1/log-payload` | log entry payload (no `schema` field) | `payload_hash` |
| `YAPBET/v1/head` | signed head C6 | signed |
| `YAPBET/v1/key-rotation` | key-rotation statement | signed; `introduced_by`, `reference_hash` |
| `YAPBET/v1/key-set` | key set | signed |
| `YAPBET/v1/audit-entry` | operator audit-log entry (§5.10) | `entry_hash` of the audit chain |
| `YAPBET/v1/audit-head` | operator audit-log head | signed |
| `YAPBET/v1/deposit-receipt` | deposit credit receipt (§5.11) | signed |
| `YAPBET/v1/grant-receipt` | welcome-grant receipt (§5.11) | signed |
| `YAPBET/v1/withdrawal-receipt` | withdrawal receipt (§5.11) | signed |
| `YAPBET/v1/anchor-leaf` | one community's head in an anchor (§5.12) | Merkle item |
| `YAPBET/v1/anchor` | anchor record C7 (§5.12) | signed; `prev_anchor_hash` |
| `YAPBET/v1/reserve-report` | reserve report (§5.13) | signed; `prev_report_hash` |
| `YAPBET/v1/balance-line` | one member's balance line (§5.13) | Merkle item |
| `YAPBET/v1/addresses` | published addresses (§5.14) | signed; `prev_publication_hash` |
| `YAPBET/v1/key-id` | `0x00 ‖ public_key` | `key_id` |
| `YAPBET/v1/anchor-key` | `uuid16(community_id)` (not a record) | `anchor_key` (§5.12) |
| `YAPBET/v1/dummy-leaf` | `pad_salt ‖ u32be(i)` (not a record) | dummy item hash of a padded tree (§7.1) |
| `YAPBET/v1/signature` | (not a hash) domain prefix of the signed bytes | §4.4 |

`yapbet.inclusion-proof/1`, `yapbet.export/1`, `yapbet.anchor-proof/1` and `yapbet.balance-statement/1` are
containers; they are never hashed or signed. YapChain's own tags (`YAP/addr/v1`, `YAP/txid/v1`, protocol §4.3) are
used only to interpret YapChain data, never for YapBet records; no YapBet tag starts with `YAP/`.

### 4.3 Record hash

`record_hash(r) = H(tag(r.schema), JCS(r))`, computed over the complete record including `schema` and `salt`.
Vectors: `records.json` (one per record type).

### 4.4 Signatures

```
signed_bytes = u8(19) ‖ "YAPBET/v1/signature" ‖ key_id (32 bytes) ‖ record_hash (32 bytes)     -- 84 bytes
signature    = Ed25519-Sign(private_key, signed_bytes)                                        -- RFC 8032, pure Ed25519
```

- Pure Ed25519 (no pre-hash, no context; Ed25519ph/ctx are not available in Web Crypto). The message is short and
  fixed-length.
- The **domain prefix** separates YapBet signatures from any other message the same key could ever sign (YapChain
  transactions use `"YAPCHAIN/TX/V2\0"`; the log-signing key must not sign those, but the prefix makes a mistake
  harmless). The **record hash** carries the record's tag, so a signature on a receipt cannot be presented as a
  signature on a head (vector `RCP-N02`). Including `key_id` binds the signature to the key the verifier will look
  up, so a signature cannot be re-attributed to another listed key (`RCP-N07`).
- Verification uses the library's RFC 8032 verify (OpenSSL via `node:crypto`, `cryptography`, Web Crypto). Both
  reject non-canonical `S`; batch verification is not used.
- Signed record types: `receipt`, `head`, `key-set`, `audit-head`, `deposit-receipt`, `grant-receipt`,
  `withdrawal-receipt`, `anchor`, `reserve-report`, `addresses`, and `key-rotation` (by two keys), all with the one
  log-signing key (§3.4). The key must be valid at the record's own time: `issued_at` (receipts, key sets),
  `signed_at` (heads, anchors, reserve reports), `valid_from` (address publications).
  Log entries, rules, leaves, checkpoints, resolutions and settlements are not signed individually: they are covered
  by the hash chain and the signed heads (§6).

### 4.5 Envelope

A signed object is transported as `{"record": {…}, "key_id": "<hex>", "signature": "<hex>"}` with exactly these
three members. The record keeps its canonical meaning; the envelope itself is not canonicalised or hashed.

## 5. Commitments and records

Each table lists the record's fields in addition to `schema`. Formats are those of §2.1; `?` = may be null.
JSON Schemas: [`schemas/`](schemas/).

### 5.1 Rules (C1) and clarifications (C1′)

`yapbet.rules/1` — version 1 of a market's rules, fixed when the market opens and committed by `MARKET_OPENED`
before any prediction can be accepted (REQ-M4, transitions M1/M3).

| Field | Format | Field | Format |
|---|---|---|---|
| `community_id`, `market_id` | uuid | `resolver` | member_id (cmid) |
| `rules_version` | uint (`"1"`) | `reviewer` | cmid? |
| `creator` | cmid | `ambiguity_rule` | `RESOLVER_DECIDES`, `INVALID` |
| `question`, `yes_means`, `source` | text | `visibility` | `OPEN`, `NAMES_HIDDEN` |
| `language` | language | `subject`, `subject_consented_at` | cmid?, timestamp? |
| `close_at`, `resolve_by` | timestamp | `resolver_may_predict`, `subject_may_predict` | bool |
| `min_stake`, `stake_cap` | amount (yip) | `dispute_window_seconds` | uint |
| `policy_version` | uint | `opened_at` | timestamp (time of the opening transition) |
| `salt` | hash (32 random bytes) | | |

`yapbet.clarification/1`: `community_id`, `market_id`, `rules_version` (uint ≥ 2), `prev_hash` (hash of rules
version *n − 1*: the rules record for n = 2, else the previous clarification), `author` (cmid), `text`,
`created_at`, `salt`. Logged by `RULES_CLARIFIED`. Clarifications form a chain; the **current rules hash** of a
market is the hash of the latest version.

### 5.2 Prediction leaves (C2)

`yapbet.prediction-leaf/1` — one per accepted prediction **or** forecast revision (P1, P2). A prediction with a
probability is one leaf (the revision shares its `seq`, [state machines §4](domain-state-machines.md#4-prediction-and-forecast-revision)).

| Field | Format | Rule |
|---|---|---|
| `community_id`, `market_id` | uuid | context binding |
| `seq` | uint? | `OPEN`: per-market sequence, contiguous from 1, shared by predictions and revisions. `NAMES_HIDDEN`: **null** — the operator keeps the sequence internally, but it is not part of the leaf, so a member's successive receipts (which carry the full leaf) cannot reveal how many predictions others made in between (PRV-A2, PRV-A3) |
| `kind` | `PREDICTION`, `FORECAST_REVISION` | |
| `visibility` | `OPEN`, `NAMES_HIDDEN` | the market's visibility |
| `participant` | member_id | `cmid` (Open) or `pmid` (names hidden) |
| `side`, `stake` | `YES`/`NO`, amount ≥ 1 yip | non-null iff `PREDICTION` |
| `probability` | probability? | null = no forecast (or forecast withdrawn by a revision) |
| `accepted_at` | timestamp | recorded time `t` (TIME-2) |
| `rules_hash` | hash | current rules hash at acceptance (§5.1) |
| `salt` | hash | 32 random bytes |

### 5.3 Receipts

`yapbet.receipt/1`, delivered in an envelope (§4.5) to the acting member only (PRV-T3).

| Field | Format | Rule |
|---|---|---|
| `community_id` | uuid | |
| `receipt_id` | uuid | |
| `kind` | `PREDICTION`, `FORECAST_REVISION`, `VOTE`, `CHALLENGE` | |
| `item_type`, `item_id` | `MARKET`/`CHALLENGE`, uuid | `MARKET` for the first three kinds |
| `recipient` | cmid | the member the receipt is issued to |
| `issued_at` | timestamp | equals the leaf's `accepted_at` / the vote's `cast_at` |
| `leaf` | prediction leaf or vote record? | the full committed record **including its salt** (the member needs it to verify inclusion) |
| `leaf_hash` | hash? | `record_hash(leaf)` |
| `log_entry` | `{index, entry_hash}`? | Open market and challenge receipts: the position of the entry that records the action; null for names-hidden leaves and votes |
| `head` | `{index, entry_hash}` | Open: equals `log_entry`. Names hidden and votes: the **latest head that already exists** when the action is accepted |
| `party_probability` | probability? | only for `CHALLENGE` receipts (REQ-H6; not scored, not logged) |

The response that carries a receipt also carries the signed head named by `head` (C6 "with every receipt").
Issuing a names-hidden receipt never creates a log entry or a head (PRV-T), which is why it references an existing
head. A receipt therefore proves, under the operator's signature: the exact leaf, its time, the rules it was made
under, and — for Open markets — its `seq` and its position in the log. A names-hidden receipt exposes **neither the
market-wide `seq` nor a leaf index**: the leaf's `seq` is null, `log_entry` is null and `head` is a pre-existing head.
The member learns the position of an own leaf only from its inclusion proof, after close (§7).

### 5.4 Prediction-set checkpoint (C3)

`yapbet.prediction-set/1`, carried by `MARKET_CLOSED` (M5), before any resolution can be proposed.

| Field | Format | Rule |
|---|---|---|
| `community_id`, `market_id`, `visibility` | | |
| `rules_hash` | hash | current rules hash at close |
| `closed_at` | timestamp | `close_at` (or the cancellation time, below) |
| `root` | hash | RFC 9162 root: `OPEN` over the leaves' `leaf_hash` in `seq` order; `NAMES_HIDDEN` over the **padded** item list (leaf hashes plus dummies, ascending bytewise, §7.1) |
| `tree_size` | uint | number of tree items: `OPEN` = `leaf_count`; `NAMES_HIDDEN` = the padded size (a power of two ≥ 8), the **only** size published |
| `leaf_count`, `total_yes`, `total_no` | uint / amount? | Open markets: number of leaves and Σ stakes per side (yip). **Null for names-hidden markets** |
| `totals_commitment` | hash? | Names-hidden markets only: `record_hash` of `yapbet.set-totals/1` `{community_id, market_id, leaf_count, total_yes, total_no, salt}` (unchanged; `leaf_count` there is the real count) |

Exact totals of a names-hidden market are never shown to members (PRV-A8), and the log is member-visible, so the
log carries only a salted commitment. The opening stays with the operator; it binds the operator to one set of
totals that an auditor (or a future dispute procedure) can check. Members check only their own leaves (§10.3).
When a market settles without having closed (cancellation in `OPEN`, M6–M8), the checkpoint is computed at the
settling transaction and carried inside `MARKET_SETTLED` (`checkpoint` non-null).

### 5.5 Resolution (C4)

`yapbet.resolution/1`, carried by `MARKET_SETTLED` (the final outcome; proposals and decisions have their own entries).

| Field | Format | Rule |
|---|---|---|
| `community_id`, `market_id` | uuid | |
| `checkpoint_hash` | hash | C3 it resolves — binds "set fixed, then resolved" |
| `outcome` | `YES`, `NO`, `INVALID`, `CANCELLED` | |
| `event_time` | timestamp? | cutoff ([verifiable markets §3.1](../architecture/verifiable-markets.md#31-outcome-known-before-close)) |
| `basis` | `PROPOSAL_UNDISPUTED`, `DISPUTE_DECISION`, `EVENT_VOID` | |
| `void_cause` | void_cause? | non-null iff `outcome = CANCELLED` ([accounting §5.5](accounting-invariants.md)) |
| `proposal_entry`, `decision_entry` | `{index, entry_hash}`? | positions of `RESOLUTION_PROPOSED` and `DISPUTE_DECIDED` |
| `evidence_hashes` | array of hash | evidence descriptors the outcome rests on (§5.7) |
| `finalized_at` | timestamp | |

### 5.6 Settlement (C5) and payout lines

`yapbet.settlement/1`, carried by `MARKET_SETTLED`. Arithmetic: [accounting invariants §5](accounting-invariants.md)
(the M0.2 reference is normative); field names follow its settlement row.

| Field | Format | Rule |
|---|---|---|
| `community_id`, `market_id`, `visibility` | | |
| `checkpoint_hash`, `resolution_hash` | hash | input commitments (C3, C4) |
| `outcome`, `event_time`, `void_cause` | | copied from C4 |
| `kind`, `reason` | settlement_kind, settlement_reason | |
| `scored` | bool | false only for `EVENT_VOID` |
| `rake_bps` | uint | `"0"` in the alpha |
| `residual_policy` | `LARGEST_REMAINDER` | |
| `total`, `eligible_total`, `late_refund_total`, `residual`, `line_count` | uint? | Open: values. Names hidden: null |
| `winning_pool`, `losing_pool` | uint? | Open: values, null iff `EVENT_VOID`. Names hidden: null |
| `totals_commitment` | hash? | names hidden only: `record_hash` of `yapbet.settlement-totals/1` (the null fields above plus `salt`) |
| `output_root` | hash | RFC 9162 root over the payout lines: `OPEN` in `first_seq` order; `NAMES_HIDDEN` over the padded, hash-sorted item list (§7.1) |
| `output_tree_size` | uint | `OPEN` = `line_count`; `NAMES_HIDDEN` = padded size (power of two ≥ 8) |
| `settled_at` | timestamp | |

`yapbet.payout-line/1` — one per member with at least one prediction: `community_id`, `market_id`, `visibility`
(the market's), `participant` (cmid or pmid), `side`, `stake_total`, `eligible_stake`, `late_refund`, `payout`
(winner: share + residual yip; refund kinds: eligible stake; loser: 0), `residual_share` (0 or 1), `amount`
(= `payout + late_refund`, the credited yip), `first_seq`, `salt`. All amounts in yip. The lines are the public
form of the settlement posting's entries ([accounting §5.2](accounting-invariants.md)).

- `OPEN`: `first_seq` = the member's first prediction in the market; lines in ascending `first_seq` order.
- `NAMES_HIDDEN` (D46): `first_seq` is **null** (`E_BAD_VALUE` otherwise): it would tell the member how many
  predictions preceded theirs. The residual tie-break (largest remainder, then eligible `first_seq`) is applied by
  the operator from its internal sequence; its result is in `payout`/`residual_share`, and the totals stay committed
  by `totals_commitment` (`yapbet.settlement-totals/1`, unchanged). Lines are ordered by `record_hash` and padded
  (§7.1).

| Market | `MARKET_SETTLED.lines` | Who gets which line |
|---|---|---|
| `OPEN` | all lines | everyone in the log; any member can recompute the whole settlement (§10.4) |
| `NAMES_HIDDEN` | empty (PRV-S2) | each participant receives only their own line, its salt and its inclusion proof under `output_root` (with the settlement notification and in exports) |

Residual (PRV-A8): a participant can still derive the exact winning-pool ratio from their own line.

### 5.6a Settlement row commitments of a market (M1.3; accepted by the owner 2026-12-02)

The database `settlement` row (DDL) carries two commitments that tie the internal ledger effect to the community
log. They are not records and not signed; a verifier recomputes them from the log.

- `input_commitment = H("YAPBET/v1/settlement-input", checkpoint_hash ‖ resolution_hash)` — the C3 and C4 hashes
  (32 bytes each, raw, in this order) that the C5 carried by `MARKET_SETTLED` names.
- `output_commitment` = C5 `output_root` (the RFC 9162 root over the payout lines, §5.6).

**Encoding.** The message is exactly 64 bytes: two fixed-length 32-byte raw hashes in a fixed order (C3 first, then
C4), with no separator, length or count. Because both parts have a fixed length and position, every message has
exactly one parse, and a swapped order gives a different message. The dedicated tag (§4.1: length-prefixed, distinct
from every record tag and from `YAPBET/v1/challenge-settlement-input`) separates this commitment from every other
hash, so a market commitment can never be presented as a challenge commitment or as the hash of a record. A
verifier receives the hashes as 64 lower-case hex digits; any other form or length is `E_BAD_VALUE`, a commitment
that differs from the recomputation is `E_HASH_MISMATCH`.

Vectors: `HSH-06` (`encoding.json`) and the `verify_settlement_commitment` cases of
[`settlement-commitments.json`](vectors/crypto/README.md): positives `SCM-01` (M1, C3 = `REC-08`, C4 = `REC-09`) and
`SCM-02` (M2, C3 = `REC-14`); negatives `SCM-N01`/`N02` (swapped order), `SCM-N04` (untagged SHA-256), `SCM-N06`
(tag without its length prefix), `SCM-N08`/`N09` (challenge tag, or a market commitment presented as a
challenge's), `SCM-N10`/`N11` (31/33-byte input), `SCM-N14`/`N16` (upper-case hex), `SCM-N17` (unknown kind),
`SCM-N18` (another resolution hash), `SCM-N20` (C4 source not matching its hash). Library:
`yapbet_canonical.settlement_input_commitment`, checked by `yapbet_canonical.verify_settlement_commitment`. (Until
M1.3 integration the code used a plain `SHA-256(C3 ‖ C4)`, which no released data carries; the tagged form follows
§4.1/§4.2.)

### 5.7 Evidence and claims

`yapbet.evidence/1`: `community_id`, `item_type`, `item_id`, `kind` (`LINK`, `NOTE`, `IMAGE`, `CLAIM`),
`content_sha256` (plain SHA-256 of the exact content bytes: the NFC UTF-8 text of a link, note or dispute claim, or
the stored re-encoded image file), `media_type` (text? e.g. `image/webp`), `added_by` (cmid, or pmid for a
names-hidden claimant), `added_at`, `salt`. Its record hash appears in `evidence_hashes` and `claim_hash`. The
content lives outside the log ([auth §10](auth-and-security.md)); erasing it leaves a salted hash from which short
notes cannot be guessed (PRV-DL7).

### 5.8 Challenge terms

`yapbet.challenge-terms/1`: `community_id`, `challenge_id`, `terms_version`, `proposer`, `opponent`, `arbiter`
(cmid?), `claim`, `yes_means`, `source`, `language`, `proposer_side`, `a`, `c`, `accept_deadline`, `close_at`,
`dispute_window_seconds`, `policy_version`, `created_at`, `salt`; `terms_hash` in `CHALLENGE_CREATED`.

### 5.8a Challenge settlement commitments (M1.3; accepted by the owner 2026-12-02)

A challenge has no C3/C4/C5 records; its `settlement` row commits to the log instead:

- `input_commitment = H("YAPBET/v1/challenge-settlement-input", terms_hash ‖ entry_hash)` — `terms_hash` of
  `CHALLENGE_CREATED` (§5.8) and the `entry_hash` (§6.1) of the **deciding entry**: the last log entry of the
  challenge that determined how the settlement could be reached.

  | Settlement path | Deciding entry |
  |---|---|
  | confirmation (H10) or silence (H11) | `CHALLENGE_OUTCOME_PROPOSED` (unchanged since M1.3) |
  | no proposal within 14 days of close (H9) | `CHALLENGE_CLOSED` |
  | arbiter decision (H14) | `CHALLENGE_DISPUTED` that names the arbiter as `decider` |
  | no agreement or no decision in time (H15) | `CHALLENGE_DISPUTED` |
  | joint decider (H13, H14 and H15 after a nomination; M1.8) | `CHALLENGE_DECIDER_ASSIGNED` |
  | moderation removal of an accepted challenge (M1.8; D108) | the `MODERATION_ACTION` entry with `target_type CHALLENGE`, `action REMOVE` and this challenge's id |
  | community closure void of a challenge (M1.8; D108 as amended by D117) | the **closure entry** of the challenge's community: the `MODERATION_ACTION` entry with `target_type COMMUNITY`, `action REMOVE` and `target_id` the community id for a staff closure; the `COMMUNITY_CLOSED` entry only for an owner closure (which by D110 never has obligations, so never a deciding entry in practice) |

  The settled outcome, `decided_by`, the arbiter's `decision` and the `void_cause` are bound by the
  `output_commitment`. A mutual cancellation (H6) has no settlement row: `CHALLENGE_CANCELLED` carries both refunds.
  The two M1.8 rows (owner decision D108, 2026-12-03) are additive: same tag, same two-hash encoding, same library
  function; no new entry type, field or tag. A challenge removed or closure-voided while still `OPEN` settles with a
  `settlement` row that carries the proposer's line only (the release of `a`); its commitment uses the same §5.8a function
  with the `MODERATION_ACTION` (removal; staff closure, `target_type COMMUNITY`) or `COMMUNITY_CLOSED` (owner closure) entry as the deciding entry.
- `output_commitment = payload_hash` (§6.1, `H("YAPBET/v1/log-payload", JCS(payload))`) of the `CHALLENGE_SETTLED`
  payload (outcome, decided by, payouts), so the row and the signed log entry cannot disagree.

**Encoding.** As in §5.6a: exactly two fixed-length 32-byte raw hashes in a fixed order (`terms_hash`, then
`entry_hash`), no separator, under a dedicated tag distinct from `YAPBET/v1/settlement-input` and from every record
tag, so the message has one parse and the commitment cannot be confused with a market's or with any record hash.
Malformed inputs are `E_BAD_VALUE`, a commitment that differs from the recomputation `E_HASH_MISMATCH`; when the
source records are supplied, a deciding entry of a type that the table above does not allow for the path, or of another
challenge, is `E_CONTEXT_MISMATCH` (the M1.3 vectors exercise the confirmation/silence row; the library function takes any
32-byte entry hash and is unchanged by M1.7).

A member verifies by locating the three entries in the log, recomputing both values and comparing them with the
settlement view. Vectors: `HSH-07` (`encoding.json`) and `settlement-commitments.json`: positives `SCM-03` (terms =
`REC-07` and a `CHALLENGE_OUTCOME_PROPOSED` entry, with the source records) and `SCM-04` (the same, hashes only);
negatives `SCM-N03` (swapped order), `SCM-N05` (untagged SHA-256), `SCM-N07` (market tag), `SCM-N12`/`N13`
(31/33-byte input), `SCM-N15` (non-hex input), `SCM-N19` (another entry hash), `SCM-N21` (deciding entry is
`CHALLENGE_ACCEPTED`). Library: `yapbet_canonical.challenge_settlement_input_commitment`, checked by
`yapbet_canonical.verify_settlement_commitment`. Stream F's first draft used a plain `SHA-256(terms_hash ‖
entry_hash)`; replaced at M1.3 integration because every YapBet hash is a tagged hash (§4.1, CF-2).

### 5.9 Votes

`yapbet.vote/1`: `community_id`, `market_id`, `dispute_id`, `voter` (cmid), `vote` (`YES`, `NO`, `INVALID`),
`cast_at`, `salt`. Each voter receives a receipt of kind `VOTE` (leaf = the vote, `head` = latest existing head); the receipt's
`recipient` must equal `vote.voter` and its `issued_at` must equal `vote.cast_at` (`E_BAD_VALUE` otherwise).
When a vote decides a dispute, `DISPUTE_DECIDED.votes_root` is the RFC 9162 root over all votes sorted by
(`cast_at`, `voter`); each voter can then prove inclusion of their vote. Open markets also list the votes
(`votes`); names-hidden markets publish only `tally` (PRV-R4).

### 5.10 Policy and audit heads

`yapbet.policy/1` (embedded in `COMMUNITY_CREATED` and `POLICY_CHANGED`): `community_id`, `policy_version`,
`min_stake`, `stake_cap` (yip), `dispute_window_seconds`, `resolver_may_predict`, `subject_may_predict`,
`default_visibility`, `members_may_invite`, `challenges_enabled`, `member_markets_allowed`, `effective_at`
([requirements §10](mvp-requirements.md#10-community-policy-fields-and-defaults)). There is no allowance: community
membership never creates or moves YAP.

Operator audit log (SEC-AL1, SEC-AL4): each `audit_event` row is hashed as the record `yapbet.audit-entry/1`, whose
fields are the row's columns of SEC-AL1 except `entry_hash` (`seq`, `at`, `actor_kind`, `actor_id`, `action`,
`target_type`, `target_id`, `community_id`, `request_id`, `ip_hash`, `user_agent_summary`, `reason`, `case_id`,
`details`, `prev_hash`) plus the `schema` field `"yapbet.audit-entry/1"` like every record (§2.3), in the value profile of §2.1 (absent values as `null`; `prev_hash` of the first entry =
64 zeros): `entry_hash = H("YAPBET/v1/audit-entry", JCS(entry))`, chained in `seq` order. The entry is never signed
individually and never leaves the operator. `yapbet.audit-head/1` (`operator_id`, `seq`, `entry_hash`, `signed_at`)
is the format for the daily signed head of that chain. It uses the same key and envelope; its own tag keeps it apart
from community heads.

### 5.11 Account receipts (deposits, grants, withdrawals)

Balances are per user, not per community ([state machines §11](domain-state-machines.md#11-yap-flows-deposits-withdrawals-chain-intents-grants)),
so YAP entering or leaving a member's balance is **never** a community-log entry. Each such event produces a signed
**account receipt** for its user only (envelope §4.5), identified by `account` (§3.2). Common fields:
`operator_id`, `chain_id` (the YapChain network whose YAP the balance holds), `account`, `receipt_id` (uuid),
`issued_at` (timestamp; the key must be valid then).

`yapbet.deposit-receipt/1` — issued when a deposit is `CREDITED` (DEP-1…DEP-5):

| Field | Format | Rule |
|---|---|---|
| `deposit_id` | uuid | the deposit row |
| `tx_id`, `height`, `block_time` | tx_id, uint, timestamp | the final YapChain transaction as observed on YapBet's own node; `block_time` is consensus time (ms precision) |
| `sender` | address | the transfer's sender |
| `reserve_address` | address | the YapBet reserve address it was sent to |
| `amount` | amount ≥ 1 | the amount credited = the transfer amount (the sender paid the fee) |
| `attribution` | `DEPOSIT_CODE`, `VERIFIED_ADDRESS`, `STAFF` | how it was attributed (D55); the deposit code itself is not in the receipt |

`yapbet.grant-receipt/1` — issued when a welcome grant is credited: `grant_id` (uuid), `kind` (`WELCOME`),
`amount` (≥ 1), see [state machines §11.4](domain-state-machines.md#114-welcome-grant). A grant moves reserve-backed YAP from the operator's grant budget to the member; it issues nothing
and has no transaction of its own (the budget was funded on chain earlier).

`yapbet.withdrawal-receipt/1` — issued at `REQUESTED`, at `FINAL` and at `REJECTED` (WD-1…WD-5), one receipt per
stage:

| Field | Format | Rule |
|---|---|---|
| `withdrawal_id` | uuid | |
| `stage` | `REQUESTED`, `FINAL`, `REJECTED` | |
| `to_address` | address | the member's withdrawal address |
| `from_address` | address? | the reserve address that signed the transfer; non-null iff `FINAL` |
| `gross` | amount | moved from the balance to `pending_withdrawal` at request |
| `net` | amount ≥ 1 | what the recipient receives (fixed at request) |
| `fee` | amount | `REQUESTED`/`REJECTED`: the previewed fee (`min_fee`, plus `account_creation_fee` if the address did not exist); `FINAL`: the fee actually signed |
| `returned` | amount | `REQUESTED`: 0; `FINAL`: `gross − net − fee` (the creation surcharge returned when the address was created meanwhile, WD-2); `REJECTED`: `gross` |
| `tx_id`, `height`, `block_time` | tx_id?, uint?, timestamp? | non-null iff `FINAL` |
| `requested_at` | timestamp | ≤ `issued_at` |

Identities (`E_BAD_VALUE`): `REQUESTED`: `gross = net + fee`, `returned = 0`; `FINAL`: `gross = net + fee +
returned`; `REJECTED`: `gross = net + fee = returned`.

**Memos of YapBet-signed transfers.** Every YapChain transfer YapBet signs — withdrawals, deposit returns, hot-reserve
top-ups — carries an **empty memo**. Memos are public and permanent; a member's account id, withdrawal id, deposit
code or any other member data in a memo would link the member's chain activity to YapBet records. Correlation with
the obligation uses the persisted `tx_id` ([YapChain-first §5.2](../architecture/yapchain-first.md#52-lifecycle-obligation-level-exactly-once)),
never the memo. A `FINAL` withdrawal whose transaction has a non-empty memo fails §10.10 (`E_CHAIN_MISMATCH`). The
only YapBet memo on chain is the anchor memo (§5.12). Deposit memos are written by the member (the deposit code).

A deposit receipt and a `FINAL` withdrawal receipt each name one YapChain transaction; a member (or the open
verification tool) can compare them with that transaction (§10.10). An account receipt proves what the operator
credited or paid out under its signature; whether the balance it implies is covered by the reserve is the subject
of §5.13, and is not proven there either.

### 5.12 Anchors on YapChain (C7)

Once per **period** (one UTC day: period *p* covers `[p·86 400 s, (p+1)·86 400 s)` after the Unix epoch) the
`anchor` job ([state machines §10](domain-state-machines.md#10-background-jobs)) commits the latest signed head of
every community to YapChain with one `Burn {amount: 1 yip}` from the **anchor address**, memo = the anchor memo
([verifiable markets §3.2–§3.3](../architecture/verifiable-markets.md#32-periodic-anchors-vs-critical-market-checkpoints)).

**Anchor leaf** `yapbet.anchor-leaf/1`: `anchor_key` (hash), `index` (uint), `entry_hash` (hash) — the head of one
community, where `anchor_key = H("YAPBET/v1/anchor-key", uuid16(community_id))`. The key hides the community id from
anyone who does not already know it (community ids are not public) while letting a member locate their own leaf.
The leaf set contains, for every community with at least one head, the head with the greatest `index` among the
heads with `signed_at < as_of`; leaves are ordered by ascending `anchor_key` (unique), tree `ANCHOR` (§7), not
padded (CF-18).

**Anchor record** `yapbet.anchor/1`, signed by the log-signing key:

| Field | Format | Rule |
|---|---|---|
| `operator_id`, `chain_id` | | deployment and YapChain network |
| `anchor_address` | address | the only address whose `Burn`s are this deployment's anchors |
| `period` | uint | UTC day number |
| `as_of` | timestamp | exactly the end of the period: `(period + 1) · 86 400 s` (`E_BAD_VALUE`) |
| `leaf_count` | uint | number of anchor leaves = tree size |
| `root` | hash | RFC 9162 root over the leaves' record hashes |
| `memo` | hex_bytes | the exact memo bytes of the `Burn` (below) |
| `prev_anchor_hash` | hash? | record hash of the anchor of the previous anchored period (null for the first): anchors form a chain, so a replaced or skipped anchor is visible to anyone holding a later one |
| `signed_at` | timestamp | ≥ `as_of` (`E_BAD_VALUE`) |

**Memo, version 1** (exact bytes, 43 ≤ `max_memo_bytes` = 128):

```
memo = "YB" (0x59 0x42) ‖ version u8 = 0x01 ‖ period u64 big-endian ‖ root (32 bytes)      -- 43 bytes
```

Decoding rules (`E_ANCHOR_MEMO`): longer than 128 bytes (the chain would reject it anyway, YapChain S5); fewer than
3 bytes or a prefix other than `"YB"`; a version other than `0x01`; a version-1 memo of any length other than 43;
a `period` above 2⁶³ − 1. Lengths 44…128 are reserved for later versions, which get a new version byte and a new
`yapbet.anchor/<n>`; a version-1 verifier rejects them instead of guessing.

**What is signed and what lives only on chain.** The operator signs the anchor record **before** the transaction
is broadcast: it fixes the period, the leaf set, the root and the exact memo. The transaction itself (`tx_id`,
height, block time, fee, the 1 yip burned, the anchor-address signature) exists only on YapChain; the operator never
signs it with the log-signing key and the record never contains it, because the outcome of a broadcast is unknown
until it is final ([YapChain-first §5.2](../architecture/yapchain-first.md#52-lifecycle-obligation-level-exactly-once)).
Once final, the `tx_id` is delivered next to the record in the unsigned container **`yapbet.anchor-proof/1`**:
`anchor` (envelope), `tx_id` (tx_id? — null until final), `leaf` (anchor leaf? — one community's leaf),
`leaf_index` (uint?), `path` (array of hash; empty iff `leaf` is null). The chain is the evidence for the
transaction; the container only tells the verifier where to look.

Rules: one anchor per period. **Two different anchors for one period** (different `root`, `leaf_count` or
`prev_anchor_hash`), whether as signed records or as two `Burn`s from the anchor address with different memos, are
**equivocation** (`E_EQUIVOCATION`); two transactions carrying the same memo are a harmless duplicate. **A period
without a final anchor transaction is a visible gap**, reported by §10.8, not an error: the chain may have been
stalled, the operator may have failed, or the operator may be hiding that period. Costs: 1 001 yip per anchor
(1 yip burned + `min_fee`), [verifiable markets §3.3](../architecture/verifiable-markets.md#33-anchoring-cost-testnet-2-parameters).

### 5.13 Reserve reports and balance statements

**Balance line** `yapbet.balance-line/1`: `operator_id`, `period` (the report's), `account`, `available`, `in_play`
(the member's share of market and challenge escrow), `pending_withdrawal`, `total` (= the sum of the three,
`E_BAD_VALUE`), `salt` (32 random bytes, fresh per line **per report**, so lines of successive reports cannot be
linked by hash or guessed from the small set of plausible amounts). One line per user with a non-zero total at
`as_of`. Each line is thus **salted and padded**: the salt is delivered only to that member, inside their balance
statement, and the tree is padded and hash-sorted (§7.1); other members see neither the line nor its salt.

**Reserve report** `yapbet.reserve-report/1`, signed by the log-signing key, daily (`reserve_report` job):

| Field | Format | Rule |
|---|---|---|
| `operator_id`, `chain_id`, `period` | | |
| `height`, `block_time` | uint, timestamp | the final block at which the reserve balances were read on YapBet's own node |
| `as_of` | timestamp | ledger snapshot reconciled with that height (the gateway processed every block ≤ `height` and none after) |
| `reserves` | array of `{address, role (HOT, COLD), balance}` | non-empty, unique, ascending by `address` (`E_BAD_VALUE`) |
| `reserve_total` | amount | Σ `balance` |
| `liabilities` | `{members, suspense}` | amounts at `as_of`. `members`: all YAP owed to members and former members — available, in play (market and challenge escrow), pending withdrawals, balances kept claimable by deleted accounts, and YAP a deleted account released (`operator_equity:unclaimed`, held until legal question L17 is answered). `suspense`: unattributed deposits. **Deliberately two totals** ([privacy PRV-Y13a](privacy-requirements.md#4a3-off-chain-wallet-data)): stakes, settlements and releases never move YAP between them, so day-to-day differences of a report show only flows already public on YapChain plus grants and corrections |
| `liabilities_total` | amount | Σ `liabilities` |
| `operator_fees`, `grant_budget` | amount | operator-owned YAP held in the reserve |
| `operator_equity` | int | the remainder; **negative = a declared shortfall** |
| `balances_root`, `balances_tree_size` | hash, uint | root and padded size (§7.1) of tree `BALANCES` over the balance lines |
| `prev_report_hash` | hash? | record hash of the previous report (null for the first) |
| `signed_at` | timestamp | ≥ `as_of` |

Identity checked by every verifier (`E_BAD_VALUE`): `reserve_total = liabilities_total + operator_fees +
grant_budget + operator_equity` — the [YapChain-first §5.4](../architecture/yapchain-first.md#54-reserve-identity-and-solvency)
reserve identity, as stated by the operator. The anchor address's float is operator money outside the reserve and is
not listed. Σ over lines of `total`, plus the released YAP of deleted accounts, equals `members`; members cannot
check this sum (they see one line), an auditor given all lines and the unclaimed balance can. The split of `members`
into available, escrow and pending is not in the record: it would let anyone who sees successive reports follow
stakes and settlements across all communities (for example the exact pool of the only open names-hidden market).

**Publication** ([API contract §8.6](api.md#86-wallet-reserve-and-chain-outputs), PRV-Y13a): the same signed
envelope is served to members and — once the report's real line count reaches the public cohort minimum — publicly
without login, with its `record_hash` (§4.3). There is no separate public record and no unsigned public variant of
the figures.

**Balance statement** `yapbet.balance-statement/1` (container, delivered to its member only): `report` (the signed
report envelope), `line` (the member's own balance line, including its salt), `leaf_index`, `tree_size`, `path`.

> **A reserve report is not a proof of solvency.** It is a signed consistency claim. The reserve balances can be
> checked on YapChain; the liabilities cannot. The operator can omit members or liabilities, understate pending
> obligations, count the same reserve for another service, or show different reports to different people. A
> member who verifies their statement learns only that **their own** line, as they see it, is included in the
> committed total. This wording is part of every report the product displays (REQ-W8).

### 5.14 Published addresses

`yapbet.addresses/1`, signed by the log-signing key, served unauthenticated at `/.well-known/yapbet/addresses.json`
and by the API operation `getPublishedAddresses` ([API contract](api.md)) as an envelope (§4.5). It tells members
and verifiers which YapChain addresses are YapBet's, so that deposits go to the right reserve and anchors (§10.8)
and reserve reports (§10.9) are checked against the right addresses.

| Field | Format | Rule |
|---|---|---|
| `operator_id`, `chain_id` | | deployment and YapChain network |
| `genesis_hash` | hash | the network's genesis hash (YapChain tag `YAP/genesis/v2`), as configured in the gateway and compared with the node at start ([YapChain-first §5.2](../architecture/yapchain-first.md#52-lifecycle-obligation-level-exactly-once)); binds the publication to one network instance even if a chain id is reused |
| `addresses` | array of `{role (HOT, COLD, ANCHOR), address}` | unique, ascending by `address`; exactly one `ANCHOR`, at least one `HOT`, any number of `COLD` (`E_BAD_VALUE`) |
| `valid_from` | timestamp | the key must be valid at this time; strictly later than the previous publication's |
| `prev_publication_hash` | hash? | record hash of the previous publication (null for the first): publications form a chain, so an address change is never silent to someone holding an earlier one (`E_CHAIN_LINK`) |

A publication is the operator's signed claim about which addresses it controls; it does not prove control (YapChain
has no message signing). An address change takes effect at `valid_from`; reserve reports and anchors after that
time must use the new set. The first publication is pinned trust-on-first-use together with the key (CF-11).

## 6. Community log

### 6.1 Entries

Each community has one append-only log. A **log item** is `{"entry": <header>, "payload": <object or null>}`.

| Header field (`yapbet.log-entry/1`) | Format | Rule |
|---|---|---|
| `community_id` | uuid | every entry binds its community |
| `index` | uint | 0 for the first entry (`COMMUNITY_CREATED`), then +1, gap-free |
| `prev_hash` | hash | `entry_hash` of entry `index − 1`; 64 zeros for index 0 |
| `type` | log entry type (§6.3) | |
| `logged_at` | timestamp | `greatest(clock_timestamp(), previous logged_at)` taken under the log-head lock: non-decreasing along the log |
| `payload_hash` | hash | `H("YAPBET/v1/log-payload", JCS(payload))` |

`entry_hash = H("YAPBET/v1/log-entry", JCS(header))`. The **head hash** at index *i* is `entry_hash` of entry *i*.

- Item times (`accepted_at`, `window_ends_at`, …) live in payloads and follow TIME-2 per item. `logged_at` orders the
  community log; because the log-head lock is taken last ([state machines §8.1](domain-state-machines.md#81-lock-order-deadlock-avoidance)),
  two items' actions may be logged in a different order than their item times — both are shown, neither is rewritten.
- Separating `payload_hash` from the header lets a verifier check the chain when a payload is withheld (§6.5).
- Append rules: in the same transaction as the state change; unique `(community_id, index)` and
  `(community_id, source_type, source_id)` ([state machines §9.2](domain-state-machines.md#92-internal-keys)).

### 6.2 What is in a payload

Payloads contain only **ids** (uuid, cmid, pmid, key ids), **enums**, **integers** (amounts in yip), **times** and
**hashes** — never names, e-mail addresses, `user_id`s, `account` ids, YapChain addresses, transaction ids or free
text (REQ-V3, PRV-DL7). Deposits, grants and withdrawals are per user and appear only in account receipts (§5.11):
a community log never shows that a member moved YAP in or out of YapBet. Embedded records (`leaf`, `checkpoint`,
`policy`, `resolution`, `settlement`, `lines`, `rotation`) are complete records with their own `schema`; every
`community_id` inside a payload MUST equal the entry's (`E_CONTEXT_MISMATCH`).

### 6.3 Entry types and payloads

"Transition" refers to [state machines](domain-state-machines.md) §3.2 (M), §4 (P), §5.2 (H), §6.2 and to
requirements. *N.H.* = rule for `NAMES_HIDDEN` markets.

| Type | Payload fields | Appended by |
|---|---|---|
| `COMMUNITY_CREATED` | `owner` cmid, `operator_id`, `key_id` (active signing key), `policy` (policy record) | REQ-C1; index 0 |
| `POLICY_CHANGED` | `changed_by` cmid, `policy` | REQ-C7 |
| `INVITATION_CREATED` | `invitation_id`, `created_by` cmid, `expires_at`, `max_uses` | SEC-I2 (the code itself is never logged) |
| `INVITATION_REVOKED` | `invitation_id`, `revoked_by` cmid | SEC-I2; a revocation by a **member** (owner, admin or the creator, c3). A staff revocation (`staffRevokeInvitation`) is logged as `MODERATION_ACTION` with target `INVITATION` instead (M1.5 publication corrections); entries appended before that correction may carry a staff account's own community-scoped `cmid` here, which names no member, and stay valid unchanged |
| `MEMBER_JOINED` | `member` cmid, `role`, `invitation_id`? (the invitation used; null for the creator) | REQ-C4, SEC-I2 (joining creates or moves no YAP) |
| `MEMBER_LEFT` | `member` | REQ-C6 |
| `MEMBER_REMOVED` | `member`, `removed_by` cmid | REQ-C6 (staff removals: `MODERATION_ACTION`) |
| `ROLE_CHANGED` | `member`, `old_role`, `new_role`, `changed_by` | REQ-C5, ownership transfer |
| `COMMUNITY_CLOSED` | `closed_by` cmid | REQ-C8; an **owner** closure only (a staff account holds no membership: a staff closure is a `MODERATION_ACTION` with `target_type COMMUNITY`, see below) |
| `KEY_ROTATED` | `rotation` (statement), `old_key_signature`, `new_key_signature` | §3.5 |
| `OPERATOR_NOTICE` | `notice_id`, `kind` (`RESTORE_FROM_BACKUP`, `KEY_COMPROMISE`, `SETTLEMENT_FROZEN`, `SETTLEMENT_UNFROZEN`, `RESERVE_MISMATCH`), `valid_through` `{index, entry_hash}`?, `reference_hash`?, `detail_hash`? | §6.8 |
| `MARKET_OPENED` | `market_id`, `rules_hash`, `visibility`, `creator`, `resolver`, `close_at` | M1, M3 |
| `RULES_CLARIFIED` | `market_id`, `rules_version`, `prev_hash`, `clarification_hash` | REQ-M4 |
| `PREDICTION_ACCEPTED` | `leaf` (prediction leaf) | P1, **Open only** |
| `FORECAST_REVISED` | `leaf` | P2, **Open only** |
| `MARKET_CLOSED` | `checkpoint` (C3) | M5 |
| `RESOLUTION_PROPOSED` | `market_id`, `proposer` cmid, `proposer_role` (`RESOLVER`, `ADMIN`), `outcome` (`YES`, `NO`, `INVALID`), `event_time`?, `evidence_hashes`, `window_ends_at` | M9 |
| `DISPUTE_OPENED` | `market_id`, `dispute_id`, `claimant`, `claim_hash` | M11; *N.H.:* `claimant` is the `pmid` |
| `DISPUTE_JOINED` | same as `DISPUTE_OPENED` | M13; *N.H.:* `pmid` |
| `DISPUTE_DECIDER_ASSIGNED` | `market_id`, `dispute_id`, `step` (`REVIEWER`, `ADMIN`, `VOTE`), `decider` cmid? (null for `VOTE`), `deadline` | §6.2 steps 1–3 (an admin's claim is logged here) |
| `DISPUTE_DECIDED` | `market_id`, `dispute_id`, `decided_by` (`REVIEWER`, `ADMIN`, `VOTE`), `decider`?, `decision`, `outcome` (`YES`, `NO`, `INVALID`), `event_time`?, `votes` [`{voter, vote}`], `tally` `{yes, no, invalid}`?, `votes_root`?, `reason_hash`? | M14, M15; *N.H.:* `votes` = `[]`, only `tally` and `votes_root` |
| `MARKET_SETTLED` | `resolution` (C4), `settlement` (C5), `checkpoint` (C3? — only if no `MARKET_CLOSED`), `lines` (payout lines; `[]` for N.H.) | M6–M8, M10, M12, M14–M16 |
| `MODERATION_ACTION` | `case_id`, `target_type` (`MARKET`, `CHALLENGE`, `COMMENT`, `EVIDENCE`, `MEMBER`, `INVITATION`, `COMMUNITY`), `target_id` (uuid or cmid as text), `action` (`HIDE`, `REMOVE`, `RESTORE`, `APPROVE`, `REJECT`), `reason_code` (category code, [auth](auth-and-security.md)) | M8, SEC-ST5; never the reporter and never the staff account. `INVITATION` (M1.5 publication corrections): a staff revocation, `target_id` = the invitation id, `action` = `REMOVE`, `reason_code` = `STAFF_REVOCATION`, `case_id` = a new moderation case uuid; for the invitation's state it is equivalent to `INVITATION_REVOKED` (the invitation is revoked from this entry on). Staff member removals use target `MEMBER` (by `cmid`), `REMOVE`, `STAFF_REMOVAL`. `COMMUNITY` (M1.8, D117): a staff community closure, `target_id` = the community id, `action` = `REMOVE`, `reason_code` = `STAFF_CLOSURE`, `case_id` = a uuid derived deterministically from the community id; it is the closure entry (the community is closed from it, and it is the deciding entry of the closure voids, §5.8a); an owner closure keeps `COMMUNITY_CLOSED` |
| `BALANCE_CORRECTED` | `correction_id`, `member` cmid, `amount` (yip credited from operator equity; never a debit, never issuance), `reason_hash`, `ref` `{index, entry_hash}`? (the entry being corrected) | REQ-R8, [accounting §8](accounting-invariants.md) |
| `CHALLENGE_CREATED` | `challenge_id`, `terms_hash`, `proposer`, `opponent`, `arbiter`?, `proposer_side`, `a`, `c`, `accept_deadline`, `close_at` | H1 |
| `CHALLENGE_ACCEPTED` | `challenge_id`, `accepted` (F), `matched` (A), `released` (a − A) | H2 |
| `CHALLENGE_DECLINED`, `CHALLENGE_WITHDRAWN`, `CHALLENGE_EXPIRED` | `challenge_id`, `released` | H3, H4, H5 |
| `CHALLENGE_CANCELLED` | `challenge_id`, `refund_proposer`, `refund_opponent` | H6 |
| `CHALLENGE_CLOSED` | `challenge_id` | H7 |
| `CHALLENGE_OUTCOME_PROPOSED` | `challenge_id`, `proposer`, `outcome`, `event_time`?, `evidence_hashes`, `window_ends_at` | H8 |
| `CHALLENGE_DISPUTED` | `challenge_id`, `disputed_by`, `claim_hash`, `decider`? (accepted arbiter), `agreement_deadline`? | H12 |
| `CHALLENGE_DECIDER_ASSIGNED` | `challenge_id`, `decider`, `decider_deadline` | H13 |
| `CHALLENGE_SETTLED` | `challenge_id`, `outcome`, `decided_by` (`PARTIES`, `ARBITER`, `DECIDER`, `NONE`), `decision`?, `void_cause`?, `payout_proposer`, `payout_opponent` | H9–H11, H14, H15, moderation |

Challenge receipts (kind `CHALLENGE`) reference the entry of the party's action. A schema for every payload is
in [`log-entry.schema.json`](schemas/log-entry.schema.json) (`$defs/payload_<TYPE>`).

### 6.4 Names-hidden markets in the log

| Entry | Present? | Identity content |
|---|---|---|
| `MARKET_OPENED`, `RULES_CLARIFIED`, `MARKET_CLOSED`, `RESOLUTION_PROPOSED`, `MARKET_SETTLED` | yes | creator, resolver, proposer (none of them may predict: PRV-R1, PRV-R2) |
| `PREDICTION_ACCEPTED`, `FORECAST_REVISED` | **never** (PRV-T) | — |
| `DISPUTE_OPENED`, `DISPUTE_JOINED` | yes | `pmid` of the claimant, never the `cmid` |
| `DISPUTE_DECIDED` | yes | tally and `votes_root` only; reviewer/admin `cmid` (they have no position) |
| C3 / C5 totals | as commitments only | — |

The time of `DISPUTE_OPENED`/`JOINED` shows that *a* participant acted; that is inherent in a public dispute.

### 6.5 Withheld payloads

A log item MAY have `payload: null`; the chain still verifies through `payload_hash`. The MVP server **does not
withhold** payloads (they carry no personal content); the mechanism exists so that a future legal erasure duty can
be met without breaking the chain. A `KEY_ROTATED` payload can never be withheld (`E_BAD_VALUE`). Verifiers report
withheld entries as unverified content.

### 6.6 Signed heads (C6)

`yapbet.head/1`: `community_id`, `index`, `entry_hash` (of entry `index`), `signed_at`; signed envelope (§4.4).

- The server signs **one head per appended entry**, right after the append (decision CF-8): Open receipts need the
  head of their own entry, and per-entry heads make every `MARKET_CLOSED`/`MARKET_SETTLED` immediately signed.
  The daily `signed_heads` job only fills gaps. There is exactly one head per `(community, index)`; a second head
  for an index with a different `entry_hash` is equivocation (`E_EQUIVOCATION`), except the re-signing after a key
  compromise (same `entry_hash`, §3.6).
- Heads are never created because of a names-hidden prediction, revision or vote (PRV-T).
- Members receive heads with receipts, in log API responses and in exports; the SPA keeps the latest head it saw
  per community and compares it with the server's on every visit (§10.2 step 7).

### 6.7 Who can see the log

| Reader | Sees |
|---|---|
| Active members (any role) of the community | every entry and payload from index 0, all heads |
| Former members | what they downloaded while they were members; nothing appended later |
| Other communities' members, the public | nothing of the log itself (logs are not published); only the daily anchor root on YapChain (§5.12), which reveals nothing about content |
| Operator staff | everything, per [auth §7](auth-and-security.md#7-roles-and-permissions) |

Because every member sees the whole log, the log contains nothing a member may not see: no names, no free text, no
names-hidden predictions or totals, no reporters, no voters of names-hidden markets.

### 6.8 Operator notices

`OPERATOR_NOTICE` makes operational incidents part of the signed record:

| `kind` | Meaning | Fields |
|---|---|---|
| `RESTORE_FROM_BACKUP` | the database was restored ([operations §7.3](deployment-and-operations.md)); entries after `valid_through` that were issued before the restore **are void**; the notice is the first entry after the retained prefix (its `index` = `valid_through.index + 1`) | `valid_through` = last retained entry; `detail_hash` = hash of the published incident note |
| `KEY_COMPROMISE` | §3.6 | `reference_hash` = hash of the compromise rotation |
| `SETTLEMENT_FROZEN`, `SETTLEMENT_UNFROZEN` | settlements are paused / resumed (invariant failure, incident) | `detail_hash`? |
| `RESERVE_MISMATCH` | reserve reconciliation failed: withdrawals and settlement are frozen ([decisions D26′](decisions.md)) | `detail_hash` = hash of the published incident note |

After a restore, members may hold heads for indexes above `valid_through` whose `entry_hash` differs from the new
entries at those indexes. Verifiers still report this as `E_EQUIVOCATION`; tools show the notice next to it. A
notice explains a fork; it does not make it innocent — an operator rewriting history would look the same (§11).
Receipts issued after the restore point remain valid signatures and are honoured by compensation
([operations §7.3](deployment-and-operations.md)).

## 7. Merkle trees and inclusion proofs

Trees follow RFC 9162 §2.1.1 over an ordered list of 32-byte **item hashes** `d_0 … d_{n−1}` (tagged record hashes):

```
MTH({})       = SHA-256()                                   -- empty tree: e3b0c442…b855
MTH({d})      = SHA-256(0x00 ‖ d)                           -- leaf node
MTH(D[0:n])   = SHA-256(0x01 ‖ MTH(D[0:k]) ‖ MTH(D[k:n]))   -- k = largest power of two < n
```

| Tree | Items, order | Root carried in | Proof delivered to |
|---|---|---|---|
| `PREDICTION_SET` | `OPEN`: prediction leaves by `seq`, **item index = `seq − 1`**, not padded; `NAMES_HIDDEN`: **padded** (§7.1), leaf hashes and dummies by ascending item hash | C3 `root`, `tree_size` (`MARKET_CLOSED`) | each predictor, for each own leaf, at close (names hidden); Open markets need none (leaves are in the log) |
| `PAYOUT_LINES` | `OPEN`: payout lines by `first_seq`, not padded; `NAMES_HIDDEN`: **padded**, by ascending item hash | C5 `output_root`, `output_tree_size` | each participant, own line (names hidden) |
| `VOTES` | votes, by (`cast_at`, `voter`), not padded (the tally already publishes the count) | `DISPUTE_DECIDED.votes_root` | each voter |
| `ANCHOR` | anchor leaves by ascending `anchor_key`, not padded | anchor `root`, `leaf_count` (§5.12) | each member, for their community |
| `BALANCES` | balance lines, **padded**, by ascending item hash | reserve report `balances_root`, `balances_tree_size` (§5.13) | each member, own line (balance statement) |

Item hashes are tagged, so an item of one tree can never be presented as an item of another; the 0x00/0x01
prefixes separate leaf and interior nodes (no second-preimage confusion).

**Proof** `yapbet.inclusion-proof/1`: `tree`, `community_id`, `market_id`, `leaf_index`, `tree_size`, `path` (array
of hashes, RFC 9162 `PATH(m, D[n])`, bottom-up), `item` (the full record, including its salt). Verification
(RFC 9162 §2.1.3.2) with `r = SHA-256(0x00 ‖ record_hash(item))`:

```
if leaf_index ≥ tree_size: fail
fn = leaf_index; sn = tree_size − 1
for p in path:
    if sn = 0: fail
    if LSB(fn) = 1 or fn = sn:
        r = SHA-256(0x01 ‖ p ‖ r)
        if LSB(fn) = 0: repeat fn >>= 1; sn >>= 1 until LSB(fn) = 1 or fn = 0
    else:
        r = SHA-256(0x01 ‖ r ‖ p)
    fn >>= 1; sn >>= 1
ok iff sn = 0 and r = root
```

For an Open `PREDICTION_SET`, `leaf_index` must equal `seq − 1`, so the proof also shows the leaf's position. The
proof's `tree_size` must equal the committed size (C3 `tree_size`, C5 `output_tree_size`, `balances_tree_size`,
anchor `leaf_count`). Vectors: roots for 0, 1, 2, 3 and 5 items and a proof for every item (`merkle.json`), padded
trees (`padding.json`). Consistency proofs are not used (the community log is a hash chain, §14).

### 7.1 Padded trees (D46)

Names-hidden prediction sets, names-hidden payout trees and reserve-report balance trees hide their exact item count
([YapChain-first §6.1](../architecture/yapchain-first.md#61-d46-resolved-names-hidden-metadata)):

```
n          = number of real items (record hashes d_0 … d_{n−1})
P          = padded_size(n) = max(8, smallest power of two ≥ n)          -- 0→8, 1→8, 3→8, 5→8, 8→8, 9→16
pad_salt   = 32 bytes from the OS CSPRNG, one per padded tree, generated when the tree is first built
dummy_i    = H("YAPBET/v1/dummy-leaf", pad_salt ‖ u32be(i))                 for i = 0 … P − n − 1
items      = sort_ascending_bytewise(d_0 … d_{n−1}, dummy_0 … dummy_{P−n−1})
root       = MTH(items);  tree_size = P
```

- **Only `P` is ever published** (C3 `tree_size`, C5 `output_tree_size`, `balances_tree_size`, and every proof's
  `tree_size`); `n` exists only in the operator's database and in the operator-held totals openings
  (`yapbet.set-totals/1`, `yapbet.settlement-totals/1`, unchanged). A verifier rejects a padded tree whose size is
  not a power of two ≥ 8 or differs from the committed size (`E_PADDING_INVALID`). The proof depth is log₂ P.
- **Dummy items are indistinguishable from real ones** to anyone without `pad_salt`: both are SHA-256 outputs over
  inputs that contain 32 secret random bytes (a real item's record contains its own salt). No record can hash to a
  dummy (different tag, barring a SHA-256 collision), so a dummy can never be presented as a member's leaf.
- **`pad_salt` is never revealed** to members, never logged, never exported and never published. Members do not
  need it: an inclusion proof carries sibling hashes only. It may be given, with the full item list and the totals
  opening, to an auditor, who can then recompute `P` and the root (§10.7). The dummy index `i` makes dummies of one
  tree distinct; `pad_salt` makes them distinct across trees.
- **Sorting by item hash** makes a member's `leaf_index` a pseudo-random position: it reveals neither acceptance
  order nor how many items precede it. A revision is an ordinary leaf and is hidden in the same bucket.
- The set of real items is fixed when the tree is built (at close for C3, at settlement for C5, at `as_of` for a
  reserve report); the tree is never extended.
- Open trees are never padded: their items are public in the log anyway.

## 8. Salts, context binding and replay protection

### 8.1 Salts

Every commitment to a low-entropy value carries `salt` = 32 bytes from the OS CSPRNG, generated once when the record
is created and stored with it; never reused, never derived. (The vectors derive salts from a labelled TEST-ONLY
seed for determinism; production MUST NOT.)

| Record | Why salted | Salt known to |
|---|---|---|
| rules, clarification, challenge terms | after erasure, guessable text ("Will X quit by June?") must not be confirmable from the hash | all members (documents are served to members) |
| prediction leaf | side, stake, probability are guessable | Open: everyone in the log; names hidden: **only the predictor** (receipt) |
| payout line | amounts are guessable | Open: everyone; names hidden: only that participant |
| vote | a vote has three possible values | the voter |
| evidence / claim descriptor | short notes and links are guessable | members of the community |
| set-totals, settlement-totals | totals of a small pool are guessable | operator only |
| balance line | balances are guessable; fresh per report so lines are unlinkable across reports | that member only (in their balance statement) |
| `pad_salt` of a padded tree (§7.1) | makes dummies unpredictable and unlinkable | operator only (optionally an auditor); never published |

Anchor leaves, anchor records, reserve reports and account receipts carry no salt: their content is either
high-entropy (head hashes) or delivered only to the parties entitled to it.

### 8.2 Context binding

| Object | Bound to | How |
|---|---|---|
| any record | its type and version | `schema` field + tag derived from it (§4.2) |
| every community record, log entry, head, receipt | community | `community_id` field (checked against the verifier's expected community) |
| leaf, C3, C4, C5, line, vote, proof | market | `market_id`; receipt `item_id` = `leaf.market_id` |
| leaf | position | Open: `seq`, and `leaf_index = seq − 1` in proofs; names hidden: none before close (§5.3) |
| log entry | position and predecessor | `index`, `prev_hash` |
| head, Open receipt | log position | `index` + `entry_hash` |
| signature | key and record | `key_id` and `record_hash` in the signed bytes |
| rotation, key set, audit head | deployment | `operator_id` |
| account receipt | deployment, network, user | `operator_id`, `chain_id`, `account`; deposit and `FINAL` withdrawal also `tx_id` |
| anchor record | deployment, network, publishing address, period | `operator_id`, `chain_id`, `anchor_address`, `period`, `memo`; `prev_anchor_hash` to the previous anchor |
| anchor leaf | community | `anchor_key = H("YAPBET/v1/anchor-key", uuid16(community_id))` |
| reserve report, balance line | deployment, network, period | report: `operator_id`, `chain_id`, `period`; line: `operator_id`, `period`, `account` |
| address publication | deployment, network instance, predecessor | `operator_id`, `chain_id`, `genesis_hash`, `prev_publication_hash` |
| C4 → C3, C5 → C3 + C4 | inputs | `checkpoint_hash`, `resolution_hash` |
| leaf → rules | rules version | `rules_hash` |

Consequences (vectors in brackets): a receipt from another community (`RCP-N04`) or market (`RCP-N05`), an entry
spliced from another log (`LOG-N07`), a head of another community (`LOG-N10`), a proof for another market
(`MRK-N08`) or tree (`MRK-N10`), a signature made for another record type (`RCP-N02`), an anchor for another chain
(`ANC-N01`, `ANC-N02`), an address publication for another network (`ADR-N01`, `ADR-N02`), a leaf of another community (`ANC-N11`), an account receipt or balance statement of another
member (`ACC-N01`, `BST-N01`) and a balance line of another report (`BST-N04`) are all rejected. No
nonce is needed: every record names its own unique ids. Receipts cannot be replayed into a log, because a log
verifier never accepts a receipt as an entry.

## 9. Export bundles

A member's verifiable bundle for one community (`yapbet.export/1`, REQ-V2, PRV-X1–X6). It is part of the export ZIP
(`bundle-<community_id>.json`) next to the personal-data part defined in [privacy requirements](privacy-requirements.md).

| Field | Content |
|---|---|
| `community_id`, `member` (the member's cmid) | |
| `exported_at` | **not** the wall-clock export time: the latest time covered by the bundle, i.e. the maximum of every included `logged_at`, head `signed_at` and receipt `issued_at` |
| `key_set` | current signed key set (§3.7) |
| `log` | every log item from index 0 to the latest index visible to the member |
| `heads` | every signed head of the community up to that index (at least the one for the last index) |
| `documents` | the policy, rules and clarification records of markets in the log, the challenge terms, and the evidence descriptors (not the evidence content) |
| `receipts` | all of the member's receipts in the community (predictions, revisions, votes, challenges) |
| `proofs` | the member's inclusion proofs: own names-hidden leaves (`PREDICTION_SET`), own names-hidden payout lines (`PAYOUT_LINES`), own votes (`VOTES`) |

Privacy rules for bundles:
- A bundle contains only what its member may see: the community log (which is member-visible by construction,
  §6.7), documents of the community, and **the member's own** receipts, leaves, lines, votes and proofs. It never
  contains another member's names-hidden leaf, line or vote, a totals opening, `user_id`s, keys or HMAC keys
  (PRV-X5, SEC-K4). Vector `EXP-N01`/`EXP-N05`: a verifier rejects bundles that contain another member's records.
- After a `k_member` rotation the export contains one bundle per `cmid` of the member (§3.2).
- The bundle is not signed as a whole: every part is independently verifiable (§10.6).
- **Deterministic** (D46): a bundle is a function of the state it covers, so two exports of the same state are
  byte-identical after JCS and repeated exports reveal nothing but new state. Order: `log` by `index`; `heads` by
  `index` (one per index); `documents` by ascending record hash; `receipts` by (`issued_at`, `receipt_id`);
  `proofs` by (`tree`, `market_id`, `leaf_index`). A names-hidden proof shows the padded `tree_size` only.
  Verifiers reject other orders or another `exported_at` (`E_NOT_CANONICAL`).
- Account records (§5.11 receipts, §5.13 balance statements) are per user, not per community, and are never in a
  community bundle; the personal export carries them as a list of their envelopes and containers
  ([privacy requirements](privacy-requirements.md)).

**Data availability.** The bundle is the member's own copy. Verification works offline from it; if the operator
stops serving data, only what members exported (and the heads their clients cached) remains. Members are
encouraged to export after settlements they care about; the SPA keeps the latest head per community locally.

## 10. Verification procedures

Each procedure runs the parse and profile checks of §2.6 first (`E_JSON_SYNTAX`, `E_DUPLICATE_KEY`,
`E_JSON_NUMBER`, `E_INVALID_UNICODE`, `E_NOT_NFC`), then the structure checks of §2.3 (`E_SCHEMA_MISMATCH`,
`E_UNKNOWN_FIELD`, `E_MISSING_FIELD`, `E_BAD_VALUE`), then the steps below **in order**; the first failure is
reported. Both reference verifiers implement exactly this order.

Inputs common to the procedures below: the verifier's **expected context** — `operator_id` of the deployment
(operator-scoped records: `KEY_ROTATED` statements, key sets, audit heads, reserve reports, address publications are
rejected with `E_CONTEXT_MISMATCH` when it differs, before any signature check), and, where applicable,
`community_id`, `market_id` and the pinned root key or key timeline. The reference verifiers use
`operator_id = "yapbet-test"` for the vectors.

### 10.1 (a) A receipt

Input: envelope, expected `community_id` and `item_id` (and optionally `recipient`), key timeline (§10.5).

1. Structure, including kind rules: market kinds carry `leaf` and `leaf_hash`; `VOTE` ↔ vote record; `CHALLENGE`
   carries `log_entry` and no leaf (`E_BAD_VALUE`).
2. `key_id` is in the timeline (`E_UNKNOWN_KEY`).
3. Ed25519 verify of `signed_bytes(key_id, record_hash(record))` (`E_SIGNATURE_INVALID`).
4. Key valid at `issued_at` (`E_KEY_NOT_ACTIVE`, `E_KEY_COMPROMISED`, `E_KEY_ROTATED_OUT`).
5. `leaf_hash = record_hash(leaf)` (`E_HASH_MISMATCH`); `leaf.community_id`/`market_id` equal the receipt's
   (`E_CONTEXT_MISMATCH`); `leaf.kind` = `kind` and time = `issued_at`; `leaf.seq` non-null iff the leaf is
   `OPEN` (`E_BAD_VALUE`, checked with the structure); Open: `log_entry` = `head` and
   `participant` = `recipient`; names hidden and votes: `log_entry` null (`E_BAD_VALUE`).
6. `community_id`, `item_id` (and `recipient`) equal the expected context (`E_CONTEXT_MISMATCH`).
7. With the log (§10.6): the entry at `log_entry.index` has that `entry_hash` and carries this leaf; the head at
   `head.index` has that `entry_hash`; the market was opened before and closed after `head.index`; `leaf.rules_hash`
   is the current rules hash (`E_RECEIPT_NOT_IN_LOG`).

### 10.2 (b) A log segment against signed heads

Input: items for indexes `a…b`, start `(a, prev_hash)` (`a = 0` with 64 zeros, or `prev_hash` = `entry_hash` of a
head at `a − 1` the verifier already trusts), heads, community id, pinned root key.

1. For each item in order: header structure; `community_id` (`E_CONTEXT_MISMATCH`); `index` = expected
   (`E_CHAIN_INDEX`: gap, duplicate or reorder); `prev_hash` = previous `entry_hash` (`E_CHAIN_LINK`); `logged_at`
   ≥ previous (`E_TIME_ORDER`).
2. If the payload is present: payload structure for the type; `payload_hash` (`E_HASH_MISMATCH`); embedded
   `community_id`s (`E_CONTEXT_MISMATCH`). If absent: allowed except `KEY_ROTATED` (`E_BAD_VALUE`).
3. For `KEY_ROTATED`: `effective_at ≤ logged_at`, `operator_id`, then the rotation check of §10.5; record the index
   at which the old key was retired (`E_ROTATION_INVALID`).
4. Compute `entry_hash`.
5. For each head: structure; `community_id` (`E_CONTEXT_MISMATCH`); key known (`E_UNKNOWN_KEY`); signature
   (`E_SIGNATURE_INVALID`); key valid at `signed_at`; not signed by a key retired at an index ≤ head index
   (`E_KEY_ROTATED_OUT`); `entry_hash` equals the computed hash at `index` (`E_HEAD_MISMATCH`).
6. Result: the segment is verified up to the highest head index; entries after it are unverified.
7. Equivocation check: compare every head the member holds (from receipts, earlier visits, other members) with the
   heads of the same index (`E_EQUIVOCATION` if `entry_hash` differs), and check that each held head lies on the
   verified chain (step 5).

### 10.3 (c) Inclusion of an own leaf, line or vote

Input: proof, the root and committed size from the verified log (C3 `root`/`tree_size`, C5
`output_root`/`output_tree_size`, `votes_root`), expected tree, context and market visibility.

1. Proof structure, including the item's own rules (a names-hidden payout line with a `first_seq` → `E_BAD_VALUE`);
   `item.schema` matches the tree (`E_SCHEMA_MISMATCH`).
2. `tree`, `community_id`, `market_id` of proof and item, and the item's `visibility`, equal the expected ones
   (`E_CONTEXT_MISMATCH`).
3. Names-hidden item: `tree_size` is a power of two ≥ 8 and equals the committed size (`E_PADDING_INVALID`).
   Open item: `PREDICTION_SET` `leaf_index = seq − 1`; `tree_size` = committed size (`E_MERKLE_PROOF_INVALID`).
4. RFC 9162 verification (§7) against the root (`E_MERKLE_PROOF_INVALID`).
5. The member also checks that the proven item equals the item in their receipt (same leaf, same salt) and, for a
   names-hidden payout line, that `stake_total` equals the sum of their own predictions and that the payout is
   plausible for the outcome (the exact pools are hidden, PRV-A8). The member cannot check the order of the
   other items or how many of them are dummies; that is the auditor's check (§10.7).

### 10.4 (d) Settlement recomputation for an Open market

Input (from an export or the API): rules record, all leaves (from `PREDICTION_ACCEPTED`/`FORECAST_REVISED`),
C3 (from `MARKET_CLOSED` or `MARKET_SETTLED.checkpoint`), C4, C5 and the lines (from `MARKET_SETTLED`).

1. Structure of every record; all share `community_id` and `market_id` (`E_CONTEXT_MISMATCH`); visibility `OPEN`
   (`E_BAD_VALUE`; names-hidden markets cannot be recomputed by members).
2. Leaves sorted by `seq` are exactly `1…n`; every `accepted_at < close_at` (`E_CHECKPOINT_MISMATCH`).
3. C3: `root` = MTH of the leaf hashes, `leaf_count` = `tree_size` = n, `total_yes`/`total_no` = Σ stakes,
   `rules_hash` = the rules hash (`E_CHECKPOINT_MISMATCH`).
4. C4 `checkpoint_hash`, C5 `checkpoint_hash` and `resolution_hash`, and C5 `outcome`/`event_time`/`void_cause`
   equal C4's (`E_SETTLEMENT_MISMATCH`).
5. Run `settle(leaves, outcome, event_time)` exactly as [accounting invariants §5.2](accounting-invariants.md)
   (event voids ignore `event_time`; cutoff; `T`, `W`, `L`; evaluation order; `q_i`, `r_i`; residual by
   (`r_i` desc, eligible `first_seq_i` asc, member id asc)); compare `kind`, `reason`, `scored`, `total`,
   `eligible_total`, `late_refund_total`, `winning_pool`, `losing_pool`, `residual`, `rake_bps = 0`, `line_count`,
   and every line's fields except `salt`; every line has `visibility = OPEN` (`E_SETTLEMENT_MISMATCH`).
6. `output_root` = MTH of the given lines' hashes (`E_SETTLEMENT_MISMATCH`).

The member-id tie-break key is never reached (`first_seq` is unique); the public lines use `cmid`, the database
uses `user_id` ([accounting §5.3](accounting-invariants.md)).

### 10.5 (e) Key rotation chain

Input: a pinned root key `{key_id, public_key, activated_at}` and rotation payloads in order (from `KEY_ROTATED`
entries or the trust store).

1. Root: `key_id` = key id of `public_key` (`E_ROTATION_INVALID`).
2. For each rotation, with `cur` = the last key of the timeline: structure; if this statement (by hash) was already
   applied, skip; otherwise require `old_key_id = cur.key_id`, `new_key_id` = key id of `new_public_key`, the new key
   not already in the timeline, `effective_at > cur.activated_at`, `compromised_since` within
   `[cur.activated_at, effective_at]`, a valid old-key signature and a valid new-key signature
   (`E_ROTATION_INVALID`).
3. Set `cur.retired_at = effective_at` and `cur.compromised_since`; append the new key with
   `activated_at = effective_at`.
4. A key set (§3.7) is accepted iff signed by a key valid at its `issued_at` and its `keys` equal the timeline as of
   `issued_at` (`E_KEYSET_MISMATCH`).

### 10.6 Export bundle

1. Bundle structure. 2. (b) over the whole log from index 0 with the pinned root key; the last index must be covered
by a head (`E_HEAD_MISMATCH`). 3. (e) key set. 4. Canonical order and `exported_at` (§9, `E_NOT_CANONICAL`).
5. Each rules document hashes to its `MARKET_OPENED.rules_hash` (`E_HASH_MISMATCH`). 6. (a) every receipt with
`recipient = member` (`E_CONTEXT_MISMATCH`) including step 7. 7. For every own names-hidden leaf of a closed
market, a proof exists (`E_PROOF_MISSING`) and passes (c) against C3 `root`/`tree_size`. 8. Payout-line and vote
proofs pass (c) (payout lines against C5 `output_root`/`output_tree_size`) and belong to the member
(`E_CONTEXT_MISMATCH`). 9. (d) for every settled Open market (`E_DOCUMENT_MISSING` if its rules are absent);
names-hidden settlements: no lines in the log, `checkpoint_hash` matches (`E_SETTLEMENT_MISMATCH`).

### 10.7 (f) A padded tree, by an auditor

Input: tree kind, every real item, `pad_salt`, the committed `tree_size` and root. Only someone the operator gives
`pad_salt` and all items (with the totals opening) can run it; members cannot.

1. Structure of every item; all share the context (`community_id`/`market_id`, or `operator_id`/`period`); market
   items are `NAMES_HIDDEN` (`E_CONTEXT_MISMATCH`); no duplicate items (`E_BAD_VALUE`).
2. `tree_size = padded_size(n)` (`E_PADDING_INVALID`): over-padding is as invalid as under-padding.
3. Recompute the dummies and the sorted item list (§7.1); `root` = MTH (`E_ROOT_MISMATCH`: wrong order, missing or
   extra items, wrong dummies).
4. With the opening: `leaf_count`/`line_count` there = n; for `BALANCES`, the line sums match the report (§5.13).

### 10.8 (g) An anchor

Input: anchor proof container (§5.12), optionally the transaction as observed on a YapChain node the verifier
trusts, optionally a head the member holds; expected `operator_id`, `chain_id`, `anchor_address` (from the verified
address publication valid at the anchor's period, §5.14 and §10.11) and community.

1. Container and record structure, including `as_of` = end of `period` and `signed_at ≥ as_of` (`E_BAD_VALUE`) and
   the address encoding.
2. Signature and key validity at `signed_at` (§10.5).
3. `operator_id`, `chain_id`, `anchor_address` = expected (`E_CONTEXT_MISMATCH`).
4. `memo` = the version-1 encoding of (`period`, `root`) (`E_ANCHOR_MEMO`).
5. Transaction (when available): its `chain_id` = the anchor's (`E_CONTEXT_MISMATCH`); `tx_id` = the container's,
   type `BURN`, sender = `anchor_address`, amount ≥ 1, result code 0 in a committed block, memo bytes = `memo`,
   block time ≥ `as_of` (`E_CHAIN_MISMATCH`). Without a transaction the anchor is only a signed claim
   (`on_chain = false`).
6. Leaf (when present): `anchor_key` = H(`YAPBET/v1/anchor-key`, the member's community id)
   (`E_CONTEXT_MISMATCH`); RFC 9162 inclusion with `tree_size = leaf_count` (`E_MERKLE_PROOF_INVALID`).
7. Held head (when present, verified as in §10.2 step 5): same index and different `entry_hash` →
   `E_EQUIVOCATION`. A held head with a higher index is checked against the log segment from the anchored index
   (§10.2); a lower one is simply older.

**Chain-side scan** (anyone, no YapBet data needed): list the final transactions of the anchor address on a trusted
node; ignore everything that is not a `Burn` with code 0; decode each memo (`E_ANCHOR_MEMO` for a malformed memo
from the anchor address); two different roots for one period → `E_EQUIVOCATION`; identical memos → one anchor;
report every period in the requested range without an anchor as a **gap**. Two signed anchor records for one
period with different `root`, `leaf_count` or `prev_anchor_hash` are equivocation as well. YapChain offers no
per-address history yet ([YapChain-first §1](../architecture/yapchain-first.md#1-yapchain-capabilities-inspected-read-only)):
the scan reads blocks, or a YapScan index once it exists (whose answers are then trusted, not proven).

### 10.9 (h) A reserve report and a balance statement

1. Report structure (arithmetic identity, sorted unique reserves, `signed_at ≥ as_of`: `E_BAD_VALUE`; padded
   `balances_tree_size`: `E_PADDING_INVALID`), signature, key validity at `signed_at`, `operator_id` and `chain_id`
   (`E_CONTEXT_MISMATCH`).
2. Statement: line structure (`total` identity, `E_BAD_VALUE`); `line.operator_id`/`period` = the report's and
   `line.account` = the member's own account (`E_CONTEXT_MISMATCH`); `tree_size = balances_tree_size`
   (`E_PADDING_INVALID`); RFC 9162 inclusion under `balances_root` (`E_MERKLE_PROOF_INVALID`).
3. The member compares the line with the balance the application shows for `as_of`.
4. Optionally, each reserve balance against YapChain. YapChain answers account queries **at the latest height
   only**, so a balance at `height` can be checked only by someone who queried at that height or who replays the
   address's transactions; a mismatch is reported to the operator and other members, not decided by the tool.

### 10.10 (i) An account receipt

1. The receipt type is a parameter (deposit, grant or withdrawal; `E_SCHEMA_MISMATCH`); structure including the
   withdrawal identities (`E_BAD_VALUE`); signature and key validity at `issued_at`.
2. `operator_id`, `chain_id`, `account` = expected (`E_CONTEXT_MISMATCH`).
3. Transaction (optional): only deposit receipts and `FINAL` withdrawal receipts name one (`E_CHAIN_MISMATCH`
   otherwise). Same `chain_id` (`E_CONTEXT_MISMATCH`); same `tx_id`, `height`, `block_time`, type `TRANSFER`, code
   0, and — deposit: sender = `sender`, recipient = `reserve_address`, amount = `amount`; withdrawal: sender =
   `from_address`, recipient = `to_address`, amount = `net`, fee = `fee`, **empty memo** (`E_CHAIN_MISMATCH`).
   `reserve_address` and `from_address` should be in the address publication valid at the time.

### 10.11 (j) An address publication

Input: the publication envelope, optionally the previous publication the verifier holds, expected `operator_id`,
`chain_id`, `genesis_hash`.

1. Structure (unique sorted addresses, one `ANCHOR`, at least one `HOT`, valid Bech32m: `E_BAD_VALUE`); signature
   and key validity at `valid_from`.
2. `operator_id`, `chain_id`, `genesis_hash` = expected (`E_CONTEXT_MISMATCH`).
3. Without a held predecessor: `prev_publication_hash` must be null (`E_CHAIN_LINK`) — otherwise the verifier must
   first obtain the chain back to a publication it holds. With one: same deployment (`E_CONTEXT_MISMATCH`),
   `prev_publication_hash` = its record hash and `valid_from` later (`E_CHAIN_LINK`).

## 11. Limitations

What receipts, logs, proofs, exports, anchors, reserve reports and account receipts **do not** prove:

| Limitation | Detail |
|---|---|
| **Event truth** | A resolution record shows which outcome was decided and on which evidence hashes. Whether the event happened is a social judgement (evidence, disputes, review), not a cryptographic fact. |
| **Completeness** | A log shows the entries the operator chose to append. A prediction omitted consistently from C3, C4 and C5 recomputes correctly (vector `STL-02`); only the omitted member detects it, by failing to obtain a valid inclusion proof (`STL-N05`) or by holding an Open receipt for an entry that is not in the log. Members who do not check are not protected. |
| **Operator honesty** | Every signature is the operator's own. The operator can sign false times, false orders and false outcomes; the formats make such claims non-repudiable and comparable, not true. The operator always knows who is behind every `cmid` and `pmid`. |
| **No equivocation prevention** | The operator can show different logs to different members. This is **detected** only when members compare heads of the same index (`E_EQUIVOCATION`) or check held heads against a later log; nothing prevents it, and members who never compare learn nothing. Daily anchors (§5.12) improve detection, not prevention: a fork that persists across a period end becomes checkable against a public root, but only by a member who checks their head against it. |
| **Omission and selective service** | The operator can refuse to serve entries, proofs or documents, or delay heads. A missing proof is detectable by its member (`E_PROOF_MISSING`); a missing entry is detectable only against a held head or receipt. |
| **Backdating before close** | A prediction inserted before close with a false `accepted_at` and a fitting `seq` is indistinguishable from a real one. Receipts constrain the operator only relative to what members hold: a held head at index *i* proves entries ≤ *i* existed when it was obtained. Times are the operator's claims; nothing gives a lower bound on time. |
| **Names hidden is not anonymity; what still leaks** (D46) | Padding and hash-sorting (§7.1) hide the exact number of predictions, revisions and paying participants, the proof depth and the leaf positions, and leaves and receipts carry no `seq`. What remains: (1) the **size bucket** — `tree_size` tells every community member that a market had P/2 + 1 … P real items when P > 8, or at most 8 when P = 8 (and the output tree tells participants the same about paying participants); (2) **colluders** — k − 1 members who pool their own receipts, lines and pseudonym labels learn about the k-th, and in a small community the remaining participant is often obvious; (3) **published aggregates and tallies** (batched every 30 min, PRV-A3) and the timing of public entries such as `DISPUTE_OPENED`; (4) **chain linkage** — deposits and withdrawals are public YapChain transactions between a member's address and the reserve: anyone can see when an address deposits or withdraws and how much, and someone who knows the address's owner can watch their YapBet funding (they are never tied to a market, a community or an `account`, but timing near a market's close can suggest a connection); (5) **the operator** knows everything, including every identity behind every pseudonym. |
| **Names-hidden markets: weaker ordering evidence** | Their leaves are not in the log. Ordering among leaves rests on the `accepted_at` claimed by the operator (the leaves carry no `seq`); each receipt only shows the head that existed at acceptance, and the C3 root at close fixes the set. A member cannot see others' leaves, so they cannot check others' times, the totals (committed but not opened, PRV-A8), or the settlement of anyone but themselves. |
| **Hidden totals are unopened** | The `totals_commitment` binds the operator to one set of totals, but no member can check it; only an auditor given the opening could. Likewise no member can check that a padded tree has the right number of dummies or real items (§10.7); a member checks only that their own item is in it. |
| **Anchors** | An anchor proves that its root existed **no later than** its block time ([verifiable markets §3.2](../architecture/verifiable-markets.md#32-periodic-anchors-vs-critical-market-checkpoints), limitations 1–7). It does not prove ordering inside a period, that rules preceded predictions, that a set was fixed before resolution, any lower time bound, completeness, truth or uniqueness: the operator can publish two anchors for one period (detected as equivocation by whoever compares) or skip a period (a visible gap, not a proof of misconduct). The chain stores 43 bytes; the log stays with the operator and with members' exports. A verifier trusts the YapChain node it queries (there are no light clients or state proofs). The leaf count reveals the number of communities with a head to members who receive an anchor record. |
| **Reserve reports are not solvency proofs** | A report states balances the operator observed and liabilities the operator chose to list. Reserve balances are checkable on YapChain (at the stated height only with effort, §10.9); liabilities are not: omitted members or obligations, understated pending withdrawals, a reserve shared with another service, or different reports for different readers are not detected by the formats. A member's balance statement shows that their own line is in the committed total. The bucketed balance tree still reveals the member count bucket. |
| **Account receipts** | A deposit or withdrawal receipt shows what the operator credited or paid and can be matched with a public transaction; it says nothing about the balance the operator will honour later, and a grant receipt has no on-chain counterpart. Receipts are delivered to their user only, but the transactions they name are public. |
| **Data availability** | Verification needs data from the operator or from members' exports. If the operator disappears, what members did not export is gone; signed heads members hold remain evidence of what existed. |
| **Restores and key compromise** | A restore (§6.8) produces exactly the fork pattern of an equivocating operator; the `OPERATOR_NOTICE` explains it but cannot prove good faith. After a key compromise, any object signed by the old key may be forged and backdated; only objects obtained before the announcement are reliable. |
| **Small-group inference** | Formats hide nothing that the product shows: pseudonyms, tallies and aggregates still allow inference in small communities ([privacy model §3.1](../architecture/privacy-model.md#31-inference-risks-in-hidden-identity-mode)). |
| **Signature scope** | A valid signature proves possession of the signing key, not who operated it; key storage is an operational control ([auth §9](auth-and-security.md#9-secrets-keys-and-backups)). |

## 12. Error codes

| Code | Meaning |
|---|---|
| `E_JSON_SYNTAX` | not valid JSON text |
| `E_DUPLICATE_KEY` | an object repeats a member name |
| `E_JSON_NUMBER` | a JSON number appears (integers must be strings) |
| `E_INVALID_UNICODE` | a string contains an unpaired surrogate |
| `E_NOT_NFC` | a string or member name is not NFC |
| `E_SCHEMA_MISMATCH` | `schema` is not the expected type/version, or an item of the wrong record type |
| `E_UNKNOWN_FIELD` | a field not defined for the record |
| `E_MISSING_FIELD` | a defined field is absent |
| `E_BAD_VALUE` | a value violates its format or a cross-field rule |
| `E_UNKNOWN_KEY` | `key_id` is not in the key timeline |
| `E_SIGNATURE_INVALID` | Ed25519 verification failed |
| `E_KEY_NOT_ACTIVE` | signed before the key was activated |
| `E_KEY_ROTATED_OUT` | signed by a key after its retirement (time or log index) |
| `E_KEY_COMPROMISED` | signed by a key at or after its declared compromise time |
| `E_ROTATION_INVALID` | rotation statement or its signatures invalid, or out of chain order |
| `E_KEYSET_MISMATCH` | published key set disagrees with the rotation chain |
| `E_CONTEXT_MISMATCH` | wrong community, market, tree, recipient or operator binding (replay) |
| `E_HASH_MISMATCH` | a committed hash does not match its content |
| `E_CHAIN_INDEX` | entry index gap, duplicate or reordering |
| `E_CHAIN_LINK` | `prev_hash` does not match the previous entry, or an address publication does not link to its predecessor |
| `E_TIME_ORDER` | `logged_at` decreases |
| `E_HEAD_MISMATCH` | a head does not match the log (or the log end is not covered by a head) |
| `E_EQUIVOCATION` | two valid heads for one index with different entry hashes |
| `E_MERKLE_PROOF_INVALID` | inclusion proof does not verify, or wrong index/size |
| `E_PROOF_MISSING` | an own names-hidden leaf of a closed market has no proof |
| `E_RECEIPT_NOT_IN_LOG` | a receipt's log position, head or rules do not match the log |
| `E_CHECKPOINT_MISMATCH` | C3 does not match the leaves |
| `E_SETTLEMENT_MISMATCH` | C4/C5 or the lines do not match the recomputation |
| `E_DOCUMENT_MISSING` | a document needed for verification is absent |
| `E_PADDING_INVALID` | a padded tree's size is not a power of two ≥ 8, differs from the committed size, or is not `padded_size(n)` (§7.1) |
| `E_ROOT_MISMATCH` | a recomputed padded tree (§10.7) does not give the committed root |
| `E_ANCHOR_MEMO` | an anchor memo is too long, not an anchor memo, of an unsupported version or length, or does not encode the record's period and root |
| `E_CHAIN_MISMATCH` | an observed YapChain transaction differs from the record that names it, or no transaction belongs to the record |
| `E_NOT_CANONICAL` | an export bundle is not in its canonical order or its `exported_at` is not the latest covered time |

## 13. Schemas, vectors and tools

| Artefact | Path |
|---|---|
| JSON Schemas (draft 2020-12), one per record type + `common.schema.json` | [`schemas/`](schemas/) (32 files; `$id` base `https://spec.yapbet.invalid/schemas/`) |
| Test vectors (133 positive, 187 negative, 14 files) | [`vectors/crypto/`](vectors/crypto/) and its [README](vectors/crypto/README.md) |
| Generator + Python reference verifier | [`tools/gen_crypto_vectors.py`](tools/gen_crypto_vectors.py) |
| Independent verifier (Node.js built-ins only) | [`tools/verify_crypto_vectors.mjs`](tools/verify_crypto_vectors.mjs) |
| Schema validation of all vectors | [`tools/validate_schemas.py`](tools/validate_schemas.py) |

```sh
uv run --no-project --with rfc8785==0.1.4 --with cryptography==50.0.2 python docs/spec/tools/gen_crypto_vectors.py [--check]
node docs/spec/tools/verify_crypto_vectors.mjs
uv run --no-project --with jsonschema==4.25.1 --with referencing==0.37.0 python docs/spec/tools/validate_schemas.py
```

Pinned: Python `rfc8785==0.1.4`, `cryptography==50.0.2`, `jsonschema==4.25.1`, `referencing==0.37.0`; Node.js
v26 (`node:crypto` only). Generation is deterministic: TEST-ONLY seeds, salts derived by HMAC from a labelled test
seed, Ed25519 deterministic signatures; `--check` compares a fresh generation with the files byte for byte. JSON
Schema cannot express NFC, duplicate names, the 2⁶³ − 1 bound, hashes, signatures, Bech32m checksums, sums or
field equalities; the thirteen structural negatives it cannot catch are listed in `validate_schemas.py` and rejected by
both verifiers. YapChain transactions in the vectors are **observations** (the fields a node reports for a final
transaction) with placeholder TEST-ONLY `tx_id`s; the verifiers compare fields and do not decode YapChain bytes
(no second YCS implementation, [YapChain-first §5.1](../architecture/yapchain-first.md#51-boundary)).

## 14. Versioning and forward compatibility

- **Anchors** are defined in §5.12 (memo version 1). Critical market checkpoints (K1–K4,
  [verifiable markets §3.2](../architecture/verifiable-markets.md#32-periodic-anchors-vs-critical-market-checkpoints))
  are deferred; they would need a new memo version (lengths 44…128 are reserved) and a new record schema. No record
  other than the 43-byte anchor memo is ever published on chain.
- **Other networks:** `chain_id` is in every account receipt, anchor and reserve report; a mainnet deployment uses
  its own `operator_id`, keys, addresses (HRP `yap`) and chain id, so testnet records can never verify as mainnet
  records.
- **Merkle-tree log** (later): a `yapbet.log-entry/2` with RFC 9162 consistency proofs can start at a new index with
  a `prev_hash` link to the last v1 entry; v1 entries keep verifying.
- **Algorithms:** `algorithm` and the `0x00` byte in `key_id` leave room for another signature scheme; a new scheme
  needs a new key-set and rotation schema version.
- Unknown schema versions are rejected, never guessed.

## 15. Decisions and changes

### 15.1 Decisions for the owner

| # | Decision (recommended) | Alternatives | Consequence |
|---|---|---|---|
| CF-1 | All integers as decimal strings | JSON numbers within I-JSON range with JCS number rules | no float/precision edge cases in any language; slightly larger JSON |
| CF-2 | Keep the M0.3/YapChain tagged hash | BIP-340 double-tag hash; plain SHA-256 with a prefix byte | one hashing convention across YapChain and YapBet |
| CF-3 | Lower-case hex for all bytes | base64url (25 % shorter) | simpler tooling and display; larger exports |
| CF-4 | `cmid`/`pmid` = 128-bit truncation, base32 (26 chars) | full 256 bits (52 chars) | readable ids; collision risk negligible at community sizes |
| CF-5 | `key_id` = full 32-byte tagged hash | 8- or 16-byte truncation | unambiguous; displayed shortened |
| CF-6 | One operator-wide signing key | one key per community | one rotation for all; a compromise affects all communities |
| CF-7 | Names-hidden totals only as salted commitments (PRV-A8) | reveal exact totals after settlement; no commitment | privacy rule kept; members cannot verify hidden totals (§11) |
| CF-8 | One signed head per appended entry | batched heads (daily or per transition) | Open receipts carry their own head; more signatures (cheap) |
| CF-9 | Payload hash separate from the header | hash the whole entry | allows withheld payloads (future erasure duty) without breaking the chain |
| CF-10 | Rotation signed by old **and** new key | old key only | proof of possession; one more signature |
| CF-11 | Trust-on-first-use key pinning + displayed fingerprint | key published in several independent channels | simple; a first-contact attack is possible but visible on comparison |
| CF-12 | Log entry types added beyond the state-machine tables (`INVITATION_*`, `RULES_CLARIFIED`, `DISPUTE_DECIDER_ASSIGNED`, `CHALLENGE_DECIDER_ASSIGNED`, `CHALLENGE_SETTLED`, `POLICY_CHANGED`, `ROLE_CHANGED`, `BALANCE_CORRECTED`, `OPERATOR_NOTICE`, membership types) | fewer, generic entries | every community state change has a defined entry |
| CF-13 | D46 padding: `P = max(8, next power of two)`, dummies `H("YAPBET/v1/dummy-leaf", pad_salt ‖ u32be(i))`, items sorted by hash; `pad_salt` never revealed to members or published (auditor only) | publish `pad_salt` after settlement; random dummies without a salt | only the bucket leaks; an auditor can still recompute the tree; members cannot check padding |
| CF-14 | Pad **also** the names-hidden payout tree and the reserve-report balance tree | pad the prediction set only (D46 text) | otherwise `output_tree_size` would reveal the exact number of paying participants, and `balances_tree_size` the exact number of funded users |
| CF-15 | `account` id = HMAC of `user_id` under `k_member`, only in account records | `user_id`; the member's YapChain address | no internal id and no chain linkage in signed records; one stable id per user |
| CF-16 | Anchor record signed **before** broadcast; `tx_id` delivered unsigned next to it | sign after finality with `tx_id` inside | the signature never depends on an ambiguous broadcast outcome; the chain itself is the evidence of the transaction |
| CF-17 | Memo version 1 is exactly 43 bytes; 44…128 reserved | allow trailing data in version 1 | one byte string per (period, root); no ambiguity |
| CF-18 | Anchor tree keyed by `anchor_key`, sorted, **not padded** | padded like D46 | the community count is operator-level metadata and is shown only to members who receive anchor records |
| CF-19 | M0.5 drafts were never deployed: field changes (`allowance` removed, `tree_size`, `output_tree_size`, `visibility` and nullable `first_seq` in lines) keep version `/1` | bump to `/2` | no old records exist; once any record is produced, §2.5 applies strictly |
| CF-21 | Signed address publication (`yapbet.addresses/1`) chained by `prev_publication_hash` and bound to `genesis_hash`; YapBet-signed transfers carry an empty memo | addresses only in documentation; memo with a reference | verifiers know which addresses to check; no member data on chain |
| CF-20 | Reserve report: signed `operator_equity` (may be negative), arithmetic checked by verifiers, `prev_report_hash` chain | unsigned figures; no chain | a declared shortfall is representable; skipped or replaced reports are visible |
| CF-22 | Reserve-report liabilities as two merged totals `{members, suspense}`; record version stays `/1` (CF-19: no record has been produced) | five categories (member available, market escrow, challenge escrow, pending withdrawals, suspense); a separate rounded public record with a commitment to the exact breakdown | the category split leaks internal stakes and settlements to anyone comparing reports (PRV-Y13a); merged totals keep every figure exact and the identity checkable with one record |

### 15.2 Changes from the M0.3 conceptual formats

| [Verifiable markets §4](../architecture/verifiable-markets.md#4-formats-conceptual) | Here | Why |
|---|---|---|
| `entry_hash = H(tag, prev_hash ‖ index ‖ type ‖ payload_hash)` | `entry_hash = H("YAPBET/v1/log-entry", JCS(header))`; the header also has `community_id`, `logged_at`, `schema` | one encoding rule (JCS) for everything; community binding |
| tags `…/leaf`, `…/head` | tags derived from schema ids (`YAPBET/v1/prediction-leaf`, `YAPBET/v1/head`, …) | schema and tag cannot diverge |
| "key id in every signature" | `signed_bytes` = domain prefix ‖ `key_id` ‖ record hash | exact domain separation |
| C2 leaf = H(tag ‖ salt ‖ market ‖ pseudonym ‖ seq ‖ time ‖ outcome ‖ stake ‖ probability) | JCS leaf record with `community_id`, `kind`, `visibility`, `rules_hash`; Open leaves use `cmid` | binds rules and community; one leaf type for predictions and revisions |
| C3 with count and totals | totals inline only for Open markets; commitment for names hidden | PRV-A8 |
| C5 output root over payouts per pseudonym | Open: lines in the log; names hidden: root only, own line + proof | PRV-S1, PRV-S2 |
| Anchor memo `"YB" ‖ version ‖ period ‖ root` | unchanged, exactly specified (§5.12) | — |

### 15.3 Changes from M0.5 (YapChain-first, M0.5.1)

| M0.5 | M0.5.1 | Why |
|---|---|---|
| amounts in points | amounts in yip (still decimal strings) | native YAP is the only currency |
| `policy.allowance`, `MEMBER_JOINED.allowance` | removed | no issuance; membership moves no YAP |
| `POINTS_CORRECTED` | `BALANCE_CORRECTED` (credit from operator equity) | no issuance account |
| names-hidden C3 sorted by leaf hash, exact size | padded to a power of two ≥ 8 with dummies (§7.1); `tree_size` added to C3 | D46 |
| payout lines by `first_seq` in every market | names hidden: `first_seq` null, padded, hash-sorted; `visibility` added; `output_tree_size` added to C5 | D46 |
| export with wall-clock `exported_at` | deterministic bundle (§9) | D46 |
| anchoring out of scope (S1) | anchor leaf, anchor record, anchor proof, memo v1 (§5.12) | D52 |
| — | deposit, grant and withdrawal receipts (§5.11) | per-user YAP flows, never in community logs |
| — | reserve report, balance line, balance statement (§5.13) | D56 |
| — | address publication (§5.14) | verifiers need signed YapBet addresses |

### 15.4 Changes in M1.5 (publication corrections)

| Before | After | Compatibility |
|---|---|---|
| a staff invitation revocation logged as `INVITATION_REVOKED` with the staff account's own `cmid` (indistinguishable from an unknown member) | logged as `MODERATION_ACTION` with the new `target_type` value `INVITATION` (`target_id` = invitation id, `action` = `REMOVE`, `reason_code` = `STAFF_REVOCATION`); member revocations unchanged | additive enum value only: no framing, tag, hash, field or schema-version change; every existing entry, head and vector verifies unchanged (vectors `LOG-06`, `LOG-N17` added, no existing case changed). A verifier older than this change rejects a new `INVITATION` entry with `E_BAD_VALUE` (fails closed) until updated; earlier `INVITATION_REVOKED` entries naming a staff `cmid` stay valid |

### 15.5 Changes in M1.8 (D117)

| Before | After | Compatibility |
|---|---|---|
| no log representation of a staff community closure (`COMMUNITY_CLOSED.closed_by` is a member `cmid`) | `MODERATION_ACTION` with the new `target_type` value `COMMUNITY` (`target_id` = community id, `action` = `REMOVE`, `reason_code` = `STAFF_CLOSURE`, `case_id` deterministic); owner closures unchanged; the §5.8a closure row names this entry | additive enum value only (the M1.5 precedent): no framing, tag, hash, field or schema-version change; every existing entry, head and vector verifies unchanged (vectors `LOG-07`, `LOG-N18` added, no existing case changed; 133 positive, 187 negative). A verifier older than this change rejects the new entry with `E_BAD_VALUE` (fails closed) until updated |

## 16. References

RFC 8259 (JSON); RFC 8785 (JCS); RFC 8032 (EdDSA/Ed25519); FIPS 180-4 (SHA-256); RFC 2104 (HMAC); RFC 4648
(base32); RFC 9162 §2.1 (Merkle tree hash, inclusion proofs); BIP-350 (Bech32m); Unicode UAX #15 (normalization
forms); JSON Schema draft 2020-12; YapChain protocol v2 §2 (chain id, HRP), §4.2 (tagged hash), §5.3 (addresses),
§6.1 (transactions, `tx_id`), §6.2 (`max_memo_bytes`); [YapChain-first](../architecture/yapchain-first.md); [verifiable markets](../architecture/verifiable-markets.md),
[privacy model](../architecture/privacy-model.md), [privacy requirements](privacy-requirements.md),
[accounting invariants](accounting-invariants.md), [auth and security](auth-and-security.md),
[database design](database-design.md), [API contract](api.md),
[deployment and operations](deployment-and-operations.md).
