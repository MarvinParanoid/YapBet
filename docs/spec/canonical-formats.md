# Canonical Receipt and Log Formats

Status: **DRAFT (M0.5)**. Normative for the MVP (stage S0). Turns the accepted direction of
[verifiable markets](../architecture/verifiable-markets.md) (commitments C1–C6, tagged hashing, JCS, Ed25519) into
exact byte-level formats, JSON Schemas ([`schemas/`](schemas/)), test vectors ([`vectors/crypto/`](vectors/crypto/))
and two independent verifiers ([`tools/`](tools/)). Public blockchain anchoring (C7, stage S1) is **out of scope**;
§14 only records what keeps the formats forward-compatible with it. Enum names follow the
[spec conventions](README.md#enumerations-single-source-of-truth).

Only established constructions are used: JSON (RFC 8259) canonicalised by JCS (RFC 8785), SHA-256 (FIPS 180-4),
HMAC-SHA-256 (RFC 2104), Ed25519 (RFC 8032), Merkle trees and inclusion proofs as in RFC 9162 §2.1, and a hash chain
with signed heads. Nothing here is a new cryptographic primitive. **A valid receipt, log or proof shows what the
operator signed and committed to; it does not show that an event happened, that the log is complete, or that the
operator is honest** (§11).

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

Communities, markets, challenges, predictions, disputes, receipts, invitations and cases have UUIDv7 primary keys
(text form §2.1). `user_id` never appears in any record of this document.

### 3.2 Member identifiers (`cmid`, `pmid`)

| Id | Exact construction |
|---|---|
| `cmid` | `base32(HMAC-SHA-256(k_member, "yapbet/v1/cmid" ‖ uuid16(community_id) ‖ uuid16(user_id))[0..16))` |
| `pmid` | `base32(HMAC-SHA-256(k_member, "yapbet/v1/pmid" ‖ uuid16(market_id) ‖ uuid16(user_id))[0..16))` |

- `"yapbet/v1/cmid"`, `"yapbet/v1/pmid"`: the 14 ASCII bytes, no terminator. `uuid16(x)`: the 16 bytes of the UUID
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
- The displayed label "Participant *n*" uses a **random** `n` in 1…99 assigned and stored at the member's first
  prediction or first comment in the market ([privacy requirements](privacy-requirements.md)); `n` is not derived
  from `pmid` and appears in no canonical record.
- Vectors: `encoding.json` `ID-*` (TEST-ONLY `k_member`).

### 3.3 Operator id

`operator_id` names one deployment (`yapbet-alpha`; vectors use `yapbet-test`). It binds operator-scoped records
(key rotations, key sets, audit heads), which belong to no community. Staging and production MUST use different
`operator_id`s and different keys.

### 3.4 Signing keys and key ids

- One **log-signing key** (Ed25519, RFC 8032) per deployment signs heads, receipts, key sets, audit heads and key
  rotations for all communities (decision CF-6). It is not a YapChain key and never signs anything else; storage
  and escrow: [auth §9.1](auth-and-security.md#91-secret-inventory-and-storage) (SEC-K1, SEC-K4, SEC-K5).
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
| `YAPBET/v1/log-entry` | log entry header | `entry_hash` |
| `YAPBET/v1/log-payload` | log entry payload (no `schema` field) | `payload_hash` |
| `YAPBET/v1/head` | signed head C6 | signed |
| `YAPBET/v1/key-rotation` | key-rotation statement | signed; `introduced_by`, `reference_hash` |
| `YAPBET/v1/key-set` | key set | signed |
| `YAPBET/v1/audit-entry` | operator audit-log entry (§5.10) | `entry_hash` of the audit chain |
| `YAPBET/v1/audit-head` | operator audit-log head | signed |
| `YAPBET/v1/key-id` | `0x00 ‖ public_key` | `key_id` |
| `YAPBET/v1/signature` | (not a hash) domain prefix of the signed bytes | §4.4 |

`yapbet.inclusion-proof/1` and `yapbet.export/1` are containers; they are never hashed or signed.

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
- Signed record types: `receipt`, `head`, `key-set`, `audit-head`, and `key-rotation` (by two keys).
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
| `min_stake`, `stake_cap` | uint | `dispute_window_seconds` | uint |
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
| `side`, `stake` | `YES`/`NO`, uint ≥ 1 | non-null iff `PREDICTION` |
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
| `root` | hash | RFC 9162 root over the leaves' `leaf_hash`: `OPEN` in `seq` order, `NAMES_HIDDEN` in ascending `leaf_hash` order (§7) |
| `leaf_count`, `total_yes`, `total_no` | uint? | Open markets: number of leaves and Σ stakes per side. **Null for names-hidden markets** |
| `totals_commitment` | hash? | Names-hidden markets only: `record_hash` of `yapbet.set-totals/1` `{community_id, market_id, leaf_count, total_yes, total_no, salt}` |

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
| `rake_bps` | uint | `"0"` in S0 |
| `residual_policy` | `LARGEST_REMAINDER` | |
| `total`, `eligible_total`, `late_refund_total`, `residual`, `line_count` | uint? | Open: values. Names hidden: null |
| `winning_pool`, `losing_pool` | uint? | Open: values, null iff `EVENT_VOID`. Names hidden: null |
| `totals_commitment` | hash? | names hidden only: `record_hash` of `yapbet.settlement-totals/1` (the null fields above plus `salt`) |
| `output_root` | hash | RFC 9162 root over the payout lines (§7) |
| `settled_at` | timestamp | |

`yapbet.payout-line/1` — one per member with at least one prediction, in ascending `first_seq` order:
`community_id`, `market_id`, `participant` (cmid or pmid), `side`, `stake_total`, `eligible_stake`, `late_refund`,
`payout` (winner: share + residual point; refund kinds: eligible stake; loser: 0), `residual_share` (0 or 1),
`amount` (= `payout + late_refund`, the credited points), `first_seq` (the member's first prediction in the market),
`salt`. The lines are the public form of the settlement posting's entries ([accounting §5.2](accounting-invariants.md)).

| Market | `MARKET_SETTLED.lines` | Who gets which line |
|---|---|---|
| `OPEN` | all lines | everyone in the log; any member can recompute the whole settlement (§10.4) |
| `NAMES_HIDDEN` | empty (PRV-S2) | each participant receives only their own line, its salt and its inclusion proof under `output_root` (with the settlement notification and in exports) |

Residual (PRV-A8): a participant can still derive the exact winning-pool ratio from their own line.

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

### 5.9 Votes

`yapbet.vote/1`: `community_id`, `market_id`, `dispute_id`, `voter` (cmid), `vote` (`YES`, `NO`, `INVALID`),
`cast_at`, `salt`. Each voter receives a receipt of kind `VOTE` (leaf = the vote, `head` = latest existing head).
When a vote decides a dispute, `DISPUTE_DECIDED.votes_root` is the RFC 9162 root over all votes sorted by
(`cast_at`, `voter`); each voter can then prove inclusion of their vote. Open markets also list the votes
(`votes`); names-hidden markets publish only `tally` (PRV-R4).

### 5.10 Policy and audit heads

`yapbet.policy/1` (embedded in `COMMUNITY_CREATED` and `POLICY_CHANGED`): `community_id`, `policy_version`,
`allowance`, `min_stake`, `stake_cap`, `dispute_window_seconds`, `resolver_may_predict`, `subject_may_predict`,
`default_visibility`, `members_may_invite`, `challenges_enabled`, `member_markets_allowed`, `effective_at`
([requirements §10](mvp-requirements.md#10-community-policy-fields-and-defaults)).

Operator audit log (SEC-AL1, SEC-AL4): each `audit_event` row is hashed as the record `yapbet.audit-entry/1`, whose
fields are the row's columns of SEC-AL1 except `entry_hash` (`seq`, `at`, `actor_kind`, `actor_id`, `action`,
`target_type`, `target_id`, `community_id`, `request_id`, `ip_hash`, `user_agent_summary`, `reason`, `case_id`,
`details`, `prev_hash`), in the value profile of §2.1 (absent values as `null`; `prev_hash` of the first entry =
64 zeros): `entry_hash = H("YAPBET/v1/audit-entry", JCS(entry))`, chained in `seq` order. The entry is never signed
individually and never leaves the operator. `yapbet.audit-head/1` (`operator_id`, `seq`, `entry_hash`, `signed_at`)
is the format for the daily signed head of that chain. It uses the same key and envelope; its own tag keeps it apart
from community heads.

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

Payloads contain only **ids** (uuid, cmid, pmid, key ids), **enums**, **integers**, **times** and **hashes** —
never names, e-mail addresses, `user_id`s or free text (REQ-V3, PRV-DL7). Embedded records (`leaf`, `checkpoint`,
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
| `INVITATION_REVOKED` | `invitation_id`, `revoked_by` cmid | SEC-I2 |
| `MEMBER_JOINED` | `member` cmid, `role`, `allowance` (points issued; `"0"` on re-join), `invitation_id`? (the invitation used; null for the creator) | REQ-C4, SEC-I2 |
| `MEMBER_LEFT` | `member` | REQ-C6 |
| `MEMBER_REMOVED` | `member`, `removed_by` cmid | REQ-C6 (staff removals: `MODERATION_ACTION`) |
| `ROLE_CHANGED` | `member`, `old_role`, `new_role`, `changed_by` | REQ-C5, ownership transfer |
| `COMMUNITY_CLOSED` | `closed_by` cmid | REQ-C8 |
| `KEY_ROTATED` | `rotation` (statement), `old_key_signature`, `new_key_signature` | §3.5 |
| `OPERATOR_NOTICE` | `notice_id`, `kind` (`RESTORE_FROM_BACKUP`, `KEY_COMPROMISE`, `SETTLEMENT_FROZEN`, `SETTLEMENT_UNFROZEN`), `valid_through` `{index, entry_hash}`?, `reference_hash`?, `detail_hash`? | §6.8 |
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
| `MODERATION_ACTION` | `case_id`, `target_type` (`MARKET`, `CHALLENGE`, `COMMENT`, `EVIDENCE`, `MEMBER`), `target_id` (uuid or cmid as text), `action` (`HIDE`, `REMOVE`, `RESTORE`, `APPROVE`, `REJECT`), `reason_code` (category code, [auth](auth-and-security.md)) | M8, SEC-ST5; never the reporter |
| `POINTS_CORRECTED` | `correction_id`, `member`, `amount`, `reason_hash`, `ref` `{index, entry_hash}`? | REQ-R8, [accounting §8](accounting-invariants.md) |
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
| Other communities' members, the public | nothing (logs are not published in S0) |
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
| `PREDICTION_SET` | `OPEN`: prediction leaves by `seq`, **item index = `seq − 1`**; `NAMES_HIDDEN`: by ascending `leaf_hash` (bytewise; salted, so the index says nothing about time) | C3 `root` (`MARKET_CLOSED`) | each predictor, for each own leaf, at close (names hidden); Open markets need none (leaves are in the log) |
| `PAYOUT_LINES` | payout lines, by `first_seq` | C5 `output_root` | each participant, own line (names hidden) |
| `VOTES` | votes, by (`cast_at`, `voter`) | `DISPUTE_DECIDED.votes_root` | each voter |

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

For an Open `PREDICTION_SET`, `leaf_index` must equal `seq − 1`, so the proof also shows the leaf's position. Where the
tree size is published (Open C3 `leaf_count`, Open C5 `line_count`) it must equal `tree_size`. Vectors: roots for
0, 1, 2, 3 and 5 items and a proof for every item (`merkle.json`). Consistency proofs are not used in S0 (the log is
a hash chain, §14).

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
| C4 → C3, C5 → C3 + C4 | inputs | `checkpoint_hash`, `resolution_hash` |
| leaf → rules | rules version | `rules_hash` |

Consequences (vectors in brackets): a receipt from another community (`RCP-N04`) or market (`RCP-N05`), an entry
spliced from another log (`LOG-N07`), a head of another community (`LOG-N10`), a proof for another market
(`MRK-N08`) or tree (`MRK-N10`), and a signature made for another record type (`RCP-N02`) are all rejected. No
nonce is needed: every record names its own unique ids. Receipts cannot be replayed into a log, because a log
verifier never accepts a receipt as an entry.

## 9. Export bundles

A member's verifiable bundle for one community (`yapbet.export/1`, REQ-V2, PRV-X1–X6). It is part of the export ZIP
(`bundle-<community_id>.json`) next to the personal-data part defined in [privacy requirements](privacy-requirements.md).

| Field | Content |
|---|---|
| `community_id`, `member` (the member's cmid), `exported_at` | |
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

**Data availability.** The bundle is the member's own copy. Verification works offline from it; if the operator
stops serving data, only what members exported (and the heads their clients cached) remains. Members are
encouraged to export after settlements they care about; the SPA keeps the latest head per community locally.

## 10. Verification procedures

Each procedure runs the parse and profile checks of §2.6 first (`E_JSON_SYNTAX`, `E_DUPLICATE_KEY`,
`E_JSON_NUMBER`, `E_INVALID_UNICODE`, `E_NOT_NFC`), then the structure checks of §2.3 (`E_SCHEMA_MISMATCH`,
`E_UNKNOWN_FIELD`, `E_MISSING_FIELD`, `E_BAD_VALUE`), then the steps below **in order**; the first failure is
reported. Both reference verifiers implement exactly this order.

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

Input: proof, the root from the verified log (C3 `root`, C5 `output_root`, `votes_root`), expected tree and context.

1. Proof structure; `item.schema` matches the tree (`E_SCHEMA_MISMATCH`).
2. `tree`, `community_id`, `market_id` of proof and item equal the expected ones (`E_CONTEXT_MISMATCH`).
3. Open `PREDICTION_SET`: `leaf_index = seq − 1`; published size (if any) = `tree_size` (`E_MERKLE_PROOF_INVALID`).
4. RFC 9162 verification (§7) against the root (`E_MERKLE_PROOF_INVALID`).
5. The member also checks that the proven item equals the item in their receipt (same leaf, same salt) and, for a
   names-hidden payout line, that `stake_total` equals the sum of their own predictions and that the payout is
   plausible for the outcome (the exact pools are hidden, PRV-A8).

### 10.4 (d) Settlement recomputation for an Open market

Input (from an export or the API): rules record, all leaves (from `PREDICTION_ACCEPTED`/`FORECAST_REVISED`),
C3 (from `MARKET_CLOSED` or `MARKET_SETTLED.checkpoint`), C4, C5 and the lines (from `MARKET_SETTLED`).

1. Structure of every record; all share `community_id` and `market_id` (`E_CONTEXT_MISMATCH`); visibility `OPEN`
   (`E_BAD_VALUE`; names-hidden markets cannot be recomputed by members).
2. Leaves sorted by `seq` are exactly `1…n`; every `accepted_at < close_at` (`E_CHECKPOINT_MISMATCH`).
3. C3: `root` = MTH of the leaf hashes, `leaf_count` = n, `total_yes`/`total_no` = Σ stakes, `rules_hash` = the
   rules hash (`E_CHECKPOINT_MISMATCH`).
4. C4 `checkpoint_hash`, C5 `checkpoint_hash` and `resolution_hash`, and C5 `outcome`/`event_time`/`void_cause`
   equal C4's (`E_SETTLEMENT_MISMATCH`).
5. Run `settle(leaves, outcome, event_time)` exactly as [accounting invariants §5.2](accounting-invariants.md)
   (event voids ignore `event_time`; cutoff; `T`, `W`, `L`; evaluation order; `q_i`, `r_i`; residual by
   (`r_i` desc, eligible `first_seq_i` asc, member id asc)); compare `kind`, `reason`, `scored`, `total`,
   `eligible_total`, `late_refund_total`, `winning_pool`, `losing_pool`, `residual`, `rake_bps = 0`, `line_count`,
   and every line's fields except `salt` (`E_SETTLEMENT_MISMATCH`).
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
by a head (`E_HEAD_MISMATCH`). 3. (e) key set. 4. Each rules document hashes to its `MARKET_OPENED.rules_hash`
(`E_HASH_MISMATCH`). 5. (a) every receipt with `recipient = member` (`E_CONTEXT_MISMATCH`) including step 7.
6. For every own names-hidden leaf of a closed market, a proof exists (`E_PROOF_MISSING`) and passes (c) against
C3. 7. Payout-line and vote proofs pass (c) and belong to the member (`E_CONTEXT_MISMATCH`). 8. (d) for every
settled Open market (`E_DOCUMENT_MISSING` if its rules are absent); names-hidden settlements: no lines in the log,
`checkpoint_hash` matches (`E_SETTLEMENT_MISMATCH`).

## 11. Limitations

What receipts, logs, proofs and exports **do not** prove:

| Limitation | Detail |
|---|---|
| **Event truth** | A resolution record shows which outcome was decided and on which evidence hashes. Whether the event happened is a social judgement (evidence, disputes, review), not a cryptographic fact. |
| **Completeness** | A log shows the entries the operator chose to append. A prediction omitted consistently from C3, C4 and C5 recomputes correctly (vector `STL-02`); only the omitted member detects it, by failing to obtain a valid inclusion proof (`STL-N05`) or by holding an Open receipt for an entry that is not in the log. Members who do not check are not protected. |
| **Operator honesty** | Every signature is the operator's own. The operator can sign false times, false orders and false outcomes; the formats make such claims non-repudiable and comparable, not true. The operator always knows who is behind every `cmid` and `pmid`. |
| **No equivocation prevention** | The operator can show different logs to different members. This is **detected** only when members compare heads of the same index (`E_EQUIVOCATION`) or check held heads against a later log; nothing in S0 prevents it, and members who never compare learn nothing. Public anchoring (S1) improves detection, not prevention. |
| **Omission and selective service** | The operator can refuse to serve entries, proofs or documents, or delay heads. A missing proof is detectable by its member (`E_PROOF_MISSING`); a missing entry is detectable only against a held head or receipt. |
| **Backdating before close** | A prediction inserted before close with a false `accepted_at` and a fitting `seq` is indistinguishable from a real one. Receipts constrain the operator only relative to what members hold: a held head at index *i* proves entries ≤ *i* existed when it was obtained. Times are the operator's claims; nothing gives a lower bound on time. |
| **Names-hidden markets: weaker ordering evidence** | Their leaves are not in the log. Ordering among leaves rests on the `accepted_at` claimed by the operator (the leaves carry no `seq`); each receipt only shows the head that existed at acceptance, and the C3 root at close fixes the set. A member cannot see others' leaves, so they cannot check others' times, the totals (committed but not opened, PRV-A8), or the settlement of anyone but themselves. |
| **Hidden totals are unopened** | The `totals_commitment` binds the operator to one set of totals, but no member can check it; only an auditor given the opening could. |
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
| `E_CHAIN_LINK` | `prev_hash` does not match the previous entry |
| `E_TIME_ORDER` | `logged_at` decreases |
| `E_HEAD_MISMATCH` | a head does not match the log (or the log end is not covered by a head) |
| `E_EQUIVOCATION` | two valid heads for one index with different entry hashes |
| `E_MERKLE_PROOF_INVALID` | inclusion proof does not verify, or wrong index/size |
| `E_PROOF_MISSING` | an own names-hidden leaf of a closed market has no proof |
| `E_RECEIPT_NOT_IN_LOG` | a receipt's log position, head or rules do not match the log |
| `E_CHECKPOINT_MISMATCH` | C3 does not match the leaves |
| `E_SETTLEMENT_MISMATCH` | C4/C5 or the lines do not match the recomputation |
| `E_DOCUMENT_MISSING` | a document needed for verification is absent |

## 13. Schemas, vectors and tools

| Artefact | Path |
|---|---|
| JSON Schemas (draft 2020-12), one per record type + `common.schema.json` | [`schemas/`](schemas/) (22 files; `$id` base `https://spec.yapbet.invalid/schemas/`) |
| Test vectors (79 positive, 80 negative) | [`vectors/crypto/`](vectors/crypto/) and its [README](vectors/crypto/README.md) |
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
Schema cannot express NFC, duplicate names, the 2⁶³ − 1 bound, hashes or signatures; the three structural negatives
it cannot catch are listed in `validate_schemas.py` and rejected by both verifiers.

## 14. Versioning and forward compatibility

- **S1 public anchoring** ([verifiable markets §3.2](../architecture/verifiable-markets.md#32-periodic-anchors-vs-critical-market-checkpoints)):
  the anchor root will be a Merkle tree over `(community anchor key → latest head)`; the head (`index`,
  `entry_hash`) defined here is that input unchanged. The anchor memo, tag `YAPBET/v1/anchor` and the anchor
  inclusion proof are S1 work; nothing in S0 records depends on them, and no S0 record is published on chain.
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
| CF-12 | Log entry types added beyond the state-machine tables (`INVITATION_*`, `RULES_CLARIFIED`, `DISPUTE_DECIDER_ASSIGNED`, `CHALLENGE_DECIDER_ASSIGNED`, `CHALLENGE_SETTLED`, `POLICY_CHANGED`, `ROLE_CHANGED`, `POINTS_CORRECTED`, `OPERATOR_NOTICE`, membership types) | fewer, generic entries | every state change of S0 has a defined entry |

### 15.2 Changes from the M0.3 conceptual formats

| [Verifiable markets §4](../architecture/verifiable-markets.md#4-formats-conceptual) | Here | Why |
|---|---|---|
| `entry_hash = H(tag, prev_hash ‖ index ‖ type ‖ payload_hash)` | `entry_hash = H("YAPBET/v1/log-entry", JCS(header))`; the header also has `community_id`, `logged_at`, `schema` | one encoding rule (JCS) for everything; community binding |
| tags `…/leaf`, `…/head` | tags derived from schema ids (`YAPBET/v1/prediction-leaf`, `YAPBET/v1/head`, …) | schema and tag cannot diverge |
| "key id in every signature" | `signed_bytes` = domain prefix ‖ `key_id` ‖ record hash | exact domain separation |
| C2 leaf = H(tag ‖ salt ‖ market ‖ pseudonym ‖ seq ‖ time ‖ outcome ‖ stake ‖ probability) | JCS leaf record with `community_id`, `kind`, `visibility`, `rules_hash`; Open leaves use `cmid` | binds rules and community; one leaf type for predictions and revisions |
| C3 with count and totals | totals inline only for Open markets; commitment for names hidden | PRV-A8 |
| C5 output root over payouts per pseudonym | Open: lines in the log; names hidden: root only, own line + proof | PRV-S1, PRV-S2 |

## 16. References

RFC 8259 (JSON); RFC 8785 (JCS); RFC 8032 (EdDSA/Ed25519); FIPS 180-4 (SHA-256); RFC 2104 (HMAC); RFC 4648
(base32); RFC 9162 §2.1 (Merkle tree hash, inclusion proofs); Unicode UAX #15 (normalization forms); JSON Schema
draft 2020-12; YapChain protocol §4.2 (tagged hash); [verifiable markets](../architecture/verifiable-markets.md),
[privacy model](../architecture/privacy-model.md), [privacy requirements](privacy-requirements.md),
[accounting invariants](accounting-invariants.md), [auth and security](auth-and-security.md),
[database design](database-design.md), [API contract](api.md),
[deployment and operations](deployment-and-operations.md).
