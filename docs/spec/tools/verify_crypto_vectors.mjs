#!/usr/bin/env node
// Independent verifier for the YapBet canonical-format test vectors (docs/spec/vectors/crypto/).
// Normative description: docs/spec/canonical-formats.md. Written separately from gen_crypto_vectors.py and
// using only Node.js built-ins: node:crypto (Ed25519, SHA-256, HMAC) plus a small strict JSON parser and a
// JCS (RFC 8785) serializer for the restricted profile (objects, arrays, strings, true, false, null).
//
// Usage (from the repository root):  node docs/spec/tools/verify_crypto_vectors.mjs [vector-dir]
// Exit status 0 iff every positive case verifies with the expected outputs and every negative case is
// rejected with exactly the expected error code.
import { createHash, createHmac, createPublicKey, verify as edVerify } from 'node:crypto';
import { readFileSync, readdirSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

class VErr extends Error { constructor(code, detail = '') { super(`${code}: ${detail}`); this.code = code; } }
const fail = (code, detail) => { throw new VErr(code, detail); };

// ---------------------------------------------------------------------------------------------------------
// Strict JSON parser: rejects duplicate member names and every number token; keeps lone surrogates so that
// the profile check can report them.
// ---------------------------------------------------------------------------------------------------------
function strictParse(text) {
  let i = 0;
  const ws = () => { while (i < text.length && ' \t\n\r'.includes(text[i])) i++; };
  const syntax = (m) => fail('E_JSON_SYNTAX', `${m} at ${i}`);
  function value() {
    ws();
    const ch = text[i];
    if (ch === '{') return object();
    if (ch === '[') return array();
    if (ch === '"') return string();
    if (ch === '-' || (ch >= '0' && ch <= '9')) fail('E_JSON_NUMBER', `at ${i}`);
    for (const [lit, v] of [['true', true], ['false', false], ['null', null]]) {
      if (text.startsWith(lit, i)) { i += lit.length; return v; }
    }
    return syntax('unexpected token');
  }
  function object() {
    i++; const o = Object.create(null); const seen = new Set(); ws();
    if (text[i] === '}') { i++; return toPlain(o); }
    for (;;) {
      ws(); if (text[i] !== '"') syntax('expected name');
      const k = string(); ws(); if (text[i] !== ':') syntax('expected :'); i++;
      const v = value();
      if (seen.has(k)) fail('E_DUPLICATE_KEY', k);
      seen.add(k); o[k] = v; ws();
      if (text[i] === ',') { i++; continue; }
      if (text[i] === '}') { i++; return toPlain(o); }
      syntax('expected , or }');
    }
  }
  function array() {
    i++; const a = []; ws();
    if (text[i] === ']') { i++; return a; }
    for (;;) {
      a.push(value()); ws();
      if (text[i] === ',') { i++; continue; }
      if (text[i] === ']') { i++; return a; }
      syntax('expected , or ]');
    }
  }
  function string() {
    i++; let s = '';
    for (;;) {
      if (i >= text.length) syntax('unterminated string');
      const c = text[i++];
      if (c === '"') return s;
      if (c.charCodeAt(0) < 0x20) syntax('control character');
      if (c !== '\\') { s += c; continue; }
      const e = text[i++];
      const simple = { '"': '"', '\\': '\\', '/': '/', b: '\b', f: '\f', n: '\n', r: '\r', t: '\t' };
      if (e in simple) s += simple[e];
      else if (e === 'u' && /^[0-9a-fA-F]{4}$/.test(text.slice(i, i + 4))) { s += String.fromCharCode(parseInt(text.slice(i, i + 4), 16)); i += 4; }
      else syntax('bad escape');
    }
  }
  const toPlain = (o) => Object.assign({}, o);
  const v = value(); ws();
  if (i !== text.length) syntax('trailing data');
  return v;
}

// ---------------------------------------------------------------------------------------------------------
// Restricted profile and JCS
// ---------------------------------------------------------------------------------------------------------
function checkStr(s, path) {
  if (!s.isWellFormed()) fail('E_INVALID_UNICODE', path);
  if (s.normalize('NFC') !== s) fail('E_NOT_NFC', path);
}
function checkProfile(v, path = '$') {
  if (v === null || typeof v === 'boolean') return;
  if (typeof v === 'number' || typeof v === 'bigint') fail('E_JSON_NUMBER', path);
  if (typeof v === 'string') return checkStr(v, path);
  if (Array.isArray(v)) { v.forEach((x, k) => checkProfile(x, `${path}[${k}]`)); return; }
  if (typeof v === 'object') { for (const [k, x] of Object.entries(v)) { checkStr(k, `${path}.<key>`); checkProfile(x, `${path}.${k}`); } return; }
  fail('E_BAD_VALUE', path);
}
// JCS for the profile: strings serialised as by ECMAScript JSON.stringify (RFC 8785 section 3.2.2.2),
// members sorted by UTF-16 code units (the default JavaScript string order), no whitespace.
function jcs(v) {
  if (v === null) return 'null';
  if (v === true) return 'true';
  if (v === false) return 'false';
  if (typeof v === 'string') return JSON.stringify(v);
  if (Array.isArray(v)) return '[' + v.map(jcs).join(',') + ']';
  if (typeof v === 'object') return '{' + Object.keys(v).sort().map((k) => JSON.stringify(k) + ':' + jcs(v[k])).join(',') + '}';
  return fail('E_JSON_NUMBER', 'jcs');
}
const canon = (v) => { checkProfile(v); return Buffer.from(jcs(v), 'utf8'); };
const same = (a, b) => jcs(a) === jcs(b);

// ---------------------------------------------------------------------------------------------------------
// Hashing, signatures, identifiers
// ---------------------------------------------------------------------------------------------------------
const sha = (...parts) => { const h = createHash('sha256'); for (const p of parts) h.update(p); return h.digest(); };
const th = (tag, msg) => { const t = Buffer.from(tag, 'ascii'); return sha(Buffer.from([t.length]), t, msg); };
function tagFor(schema) {
  const m = /^yapbet\.([a-z][a-z-]*)\/([1-9][0-9]*)$/.exec(schema);
  if (!m) fail('E_SCHEMA_MISMATCH', schema);
  return `YAPBET/v${m[2]}/${m[1]}`;
}
const rhash = (rec) => th(tagFor(rec.schema), canon(rec));
const payloadHash = (p) => th('YAPBET/v1/log-payload', canon(p));
const SIG_TAG = Buffer.from('YAPBET/v1/signature', 'ascii');
const signedBytes = (kidHex, recHash) => Buffer.concat([Buffer.from([SIG_TAG.length]), SIG_TAG, Buffer.from(kidHex, 'hex'), recHash]);
const keyIdOf = (pubHex) => th('YAPBET/v1/key-id', Buffer.concat([Buffer.from([0]), Buffer.from(pubHex, 'hex')])).toString('hex');
function edOk(pubHex, sigHex, msg) {
  try {
    const key = createPublicKey({ key: { kty: 'OKP', crv: 'Ed25519', x: Buffer.from(pubHex, 'hex').toString('base64url') }, format: 'jwk' });
    return edVerify(null, msg, key, Buffer.from(sigHex, 'hex'));
  } catch { return false; }
}
function base32(buf) {
  const A = 'abcdefghijklmnopqrstuvwxyz234567'; let bits = 0, val = 0, out = '';
  for (const b of buf) { val = (val << 8) | b; bits += 8; while (bits >= 5) { out += A[(val >>> (bits - 5)) & 31]; bits -= 5; } }
  if (bits > 0) out += A[(val << (5 - bits)) & 31];
  return out;
}
const uuidBytes = (u) => Buffer.from(u.replaceAll('-', ''), 'hex');
const memberId = (k, label, scope, user) =>
  base32(createHmac('sha256', k).update(Buffer.concat([Buffer.from(label, 'ascii'), uuidBytes(scope), uuidBytes(user)])).digest().subarray(0, 16));
const accountId = (k, user) => base32(createHmac('sha256', k).update(Buffer.concat([Buffer.from('yapbet/v1/acct', 'ascii'), uuidBytes(user)])).digest().subarray(0, 16));

// YapChain address (protocol 5.3): Bech32m (BIP-350), HRP "tyap", witness-style version 0, 32-byte account id.
const BECH = 'qpzry9x8gf2tvdw0s3jn54khce6mua7l';
const HRP = 'tyap';
function bechPolymod(vals) {
  const G = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3];
  let chk = 1;
  for (const v of vals) {
    const b = chk >>> 25;
    chk = (((chk & 0x1ffffff) << 5) ^ v) >>> 0;
    for (let i = 0; i < 5; i++) if ((b >>> i) & 1) chk = (chk ^ G[i]) >>> 0;
  }
  return chk;
}
function addressToAccountId(addr) {
  // canonical form only: lower case, expected HRP, 59 data characters, Bech32m constant, version 0, zero padding
  if (typeof addr !== 'string' || addr !== addr.toLowerCase() || addr.length > 90) return null;
  const sep = addr.lastIndexOf('1');
  if (sep < 1 || addr.slice(0, sep) !== HRP) return null;
  const data = [];
  for (const ch of addr.slice(sep + 1)) { const v = BECH.indexOf(ch); if (v < 0) return null; data.push(v); }
  if (data.length !== 59 || data[0] !== 0) return null;
  const hx = [...HRP].map((c) => c.charCodeAt(0) >> 5).concat([0], [...HRP].map((c) => c.charCodeAt(0) & 31));
  if (bechPolymod([...hx, ...data]) !== 0x2bc830a3) return null;
  let acc = 0, bits = 0; const out = [];
  for (const v of data.slice(1, -6)) { acc = ((acc << 5) | v) & 0xfff; bits += 5; if (bits >= 8) { bits -= 8; out.push((acc >> bits) & 0xff); } }
  if (bits >= 5 || ((acc << (8 - bits)) & 0xff) !== 0 || out.length !== 32) return null;
  return Buffer.from(out);
}

// ---------------------------------------------------------------------------------------------------------
// Record definitions (kept independently of the Python generator; both follow canonical-formats.md)
// ---------------------------------------------------------------------------------------------------------
const ZERO32 = '0'.repeat(64);
const OPERATOR_ID = 'yapbet-test';
const ATOM = {
  u: /^(0|[1-9][0-9]{0,18})$/, p: /^[1-9][0-9]?$/, id: /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/,
  t: /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z$/, h: /^[0-9a-f]{64}$/, sig: /^[0-9a-f]{128}$/,
  m: /^[a-z2-7]{26}$/, op: /^[a-z0-9][a-z0-9-]{0,31}$/, lang: /^[a-z]{2}$/, code: /^[A-Z][A-Z0-9_]{0,39}$/,
  i: /^(0|-?[1-9][0-9]{0,18})$/, chain: /^[a-z0-9][a-z0-9-]{0,31}$/, hexb: /^(?:[0-9a-f]{2}){0,1024}$/, addr: /^.+$/,
};
const E = (s) => s.split(',');
const VOID = 'CREATOR_CANCELLED,ADMIN_CANCELLED,MODERATION_REMOVED,RESOLVER_UNAVAILABLE,NO_ELIGIBLE_REVIEWER,CHALLENGE_NO_AGREEMENT,COMMUNITY_CLOSED';
const ENUMS = {
  side: E('YES,NO'), outcome: E('YES,NO,INVALID,CANCELLED'), proposal: E('YES,NO,INVALID'), visibility: E('OPEN,NAMES_HIDDEN'),
  role: E('OWNER,ADMIN,MEMBER'), void: E(VOID), skind: E('WINNER,ONE_SIDED_REFUND,NO_STAKES,EVENT_VOID'),
  sreason: E('WINNER,NO_WINNING_STAKE,NO_LOSING_STAKE,NO_STAKES,INVALID,CANCELLED'), decision: E('CONFIRM,CHANGE,INVALID'),
  vote: E('YES,NO,INVALID'), ambiguity: E('RESOLVER_DECIDES,INVALID'), leafkind: E('PREDICTION,FORECAST_REVISION'),
  rkind: E('PREDICTION,FORECAST_REVISION,VOTE,CHALLENGE'), itemtype: E('MARKET,CHALLENGE'),
  basis: E('PROPOSAL_UNDISPUTED,DISPUTE_DECISION,EVENT_VOID'), residual: E('LARGEST_REMAINDER'), evkind: E('LINK,NOTE,IMAGE,CLAIM'),
  reason: E('ROUTINE,COMPROMISE'), alg: E('ED25519'), purpose: E('LOG_SIGNING'), kstatus: E('ACTIVE,RETIRED,COMPROMISED'),
  tree: E('PREDICTION_SET,PAYOUT_LINES,VOTES'), proposer_role: E('RESOLVER,ADMIN'), dstep: E('REVIEWER,ADMIN,VOTE'),
  decided_by: E('REVIEWER,ADMIN,VOTE'), hdecided_by: E('PARTIES,ARBITER,DECIDER,NONE'),
  modtarget: E('MARKET,CHALLENGE,COMMENT,EVIDENCE,MEMBER,INVITATION,COMMUNITY'), modaction: E('HIDE,REMOVE,RESTORE,APPROVE,REJECT'),
  notice: E('RESTORE_FROM_BACKUP,KEY_COMPROMISE,SETTLEMENT_FROZEN,SETTLEMENT_UNFROZEN,RESERVE_MISMATCH'),
  attribution: E('DEPOSIT_CODE,VERIFIED_ADDRESS,STAFF'), grantkind: E('WELCOME'), wstage: E('REQUESTED,FINAL,REJECTED'),
  rrole: E('HOT,COLD'), arole: E('HOT,COLD,ANCHOR'), txtype: E('TRANSFER,BURN'), ptree: E('PREDICTION_SET,PAYOUT_LINES,BALANCES'),
};
const OBJ = {
  pos: { index: 'u', entry_hash: 'h' },
  vote: { voter: 'm', vote: 'e:vote' },
  tally: { yes: 'u', no: 'u', invalid: 'u' },
  keyrec: { key_id: 'h', algorithm: 'e:alg', public_key: 'h', purpose: 'e:purpose', status: 'e:kstatus', activated_at: 't',
    retired_at: 't?', compromised_since: 't?', introduced_by: 'h?' },
  reserve: { address: 'addr', role: 'e:rrole', balance: 'u' },
  pubaddr: { role: 'e:arole', address: 'addr' },
  liabilities: { members: 'u', suspense: 'u' },
  chaintx: { chain_id: 'chain', tx_id: 'h', height: 'u', block_time: 't', code: 'u', type: 'e:txtype', sender: 'addr', to: 'addr?',
    amount: 'u', fee: 'u', memo: 'hexb' },
};
const RECORDS = {
  'yapbet.policy/1': { community_id: 'id', policy_version: 'u', min_stake: 'u', stake_cap: 'u', dispute_window_seconds: 'u',
    resolver_may_predict: 'b', subject_may_predict: 'b', default_visibility: 'e:visibility', members_may_invite: 'b',
    challenges_enabled: 'b', member_markets_allowed: 'b', effective_at: 't' },
  'yapbet.rules/1': { community_id: 'id', market_id: 'id', rules_version: 'u', creator: 'm', question: 's', yes_means: 's', source: 's',
    language: 'lang', close_at: 't', resolve_by: 't', resolver: 'm', reviewer: 'm?', ambiguity_rule: 'e:ambiguity',
    visibility: 'e:visibility', subject: 'm?', subject_consented_at: 't?', resolver_may_predict: 'b', subject_may_predict: 'b',
    min_stake: 'u', stake_cap: 'u', dispute_window_seconds: 'u', policy_version: 'u', opened_at: 't', salt: 'h' },
  'yapbet.clarification/1': { community_id: 'id', market_id: 'id', rules_version: 'u', prev_hash: 'h', author: 'm', text: 's', created_at: 't', salt: 'h' },
  'yapbet.prediction-leaf/1': { community_id: 'id', market_id: 'id', seq: 'u?', kind: 'e:leafkind', visibility: 'e:visibility',
    participant: 'm', side: 'e:side?', stake: 'u?', probability: 'p?', accepted_at: 't', rules_hash: 'h', salt: 'h' },
  'yapbet.receipt/1': { community_id: 'id', receipt_id: 'id', kind: 'e:rkind', item_type: 'e:itemtype', item_id: 'id', recipient: 'm',
    issued_at: 't', leaf: 'leafitem?', leaf_hash: 'h?', log_entry: 'o:pos?', head: 'o:pos', party_probability: 'p?' },
  'yapbet.prediction-set/1': { community_id: 'id', market_id: 'id', visibility: 'e:visibility', rules_hash: 'h', closed_at: 't',
    root: 'h', tree_size: 'u', leaf_count: 'u?', total_yes: 'u?', total_no: 'u?', totals_commitment: 'h?' },
  'yapbet.set-totals/1': { community_id: 'id', market_id: 'id', leaf_count: 'u', total_yes: 'u', total_no: 'u', salt: 'h' },
  'yapbet.resolution/1': { community_id: 'id', market_id: 'id', checkpoint_hash: 'h', outcome: 'e:outcome', event_time: 't?',
    basis: 'e:basis', void_cause: 'e:void?', proposal_entry: 'o:pos?', decision_entry: 'o:pos?', evidence_hashes: 'L:h', finalized_at: 't' },
  'yapbet.settlement/1': { community_id: 'id', market_id: 'id', visibility: 'e:visibility', checkpoint_hash: 'h', resolution_hash: 'h',
    outcome: 'e:outcome', event_time: 't?', kind: 'e:skind', reason: 'e:sreason', void_cause: 'e:void?', scored: 'b', rake_bps: 'u',
    residual_policy: 'e:residual', total: 'u?', eligible_total: 'u?', late_refund_total: 'u?', winning_pool: 'u?', losing_pool: 'u?',
    residual: 'u?', line_count: 'u?', totals_commitment: 'h?', output_root: 'h', output_tree_size: 'u', settled_at: 't' },
  'yapbet.settlement-totals/1': { community_id: 'id', market_id: 'id', total: 'u', eligible_total: 'u', late_refund_total: 'u',
    winning_pool: 'u?', losing_pool: 'u?', residual: 'u', line_count: 'u', salt: 'h' },
  'yapbet.payout-line/1': { community_id: 'id', market_id: 'id', visibility: 'e:visibility', participant: 'm', side: 'e:side',
    stake_total: 'u', eligible_stake: 'u', late_refund: 'u', payout: 'u', residual_share: 'u', amount: 'u', first_seq: 'u?', salt: 'h' },
  'yapbet.vote/1': { community_id: 'id', market_id: 'id', dispute_id: 'id', voter: 'm', vote: 'e:vote', cast_at: 't', salt: 'h' },
  'yapbet.audit-head/1': { operator_id: 'op', seq: 'u', entry_hash: 'h', signed_at: 't' },
  'yapbet.evidence/1': { community_id: 'id', item_type: 'e:itemtype', item_id: 'id', kind: 'e:evkind', content_sha256: 'h',
    media_type: 's?', added_by: 'm', added_at: 't', salt: 'h' },
  'yapbet.challenge-terms/1': { community_id: 'id', challenge_id: 'id', terms_version: 'u', proposer: 'm', opponent: 'm', arbiter: 'm?',
    claim: 's', yes_means: 's', source: 's', language: 'lang', proposer_side: 'e:side', a: 'u', c: 'u', accept_deadline: 't',
    close_at: 't', dispute_window_seconds: 'u', policy_version: 'u', created_at: 't', salt: 'h' },
  'yapbet.log-entry/1': { community_id: 'id', index: 'u', prev_hash: 'h', type: 'e:logtype', logged_at: 't', payload_hash: 'h' },
  'yapbet.head/1': { community_id: 'id', index: 'u', entry_hash: 'h', signed_at: 't' },
  'yapbet.key-rotation/1': { operator_id: 'op', old_key_id: 'h', new_key_id: 'h', new_public_key: 'h', reason: 'e:reason',
    effective_at: 't', compromised_since: 't?' },
  'yapbet.key-set/1': { operator_id: 'op', issued_at: 't', keys: 'L:o:keyrec' },
  'yapbet.inclusion-proof/1': { tree: 'e:tree', community_id: 'id', market_id: 'id', leaf_index: 'u', tree_size: 'u', path: 'L:h', item: 'item' },
  'yapbet.export/1': { community_id: 'id', member: 'm', exported_at: 't', key_set: 'env:yapbet.key-set/1', log: 'L:logitem',
    heads: 'L:env:yapbet.head/1', documents: 'L:doc', receipts: 'L:env:yapbet.receipt/1', proofs: 'L:r:yapbet.inclusion-proof/1' },
  'yapbet.deposit-receipt/1': { operator_id: 'op', chain_id: 'chain', account: 'm', receipt_id: 'id', deposit_id: 'id', tx_id: 'h',
    height: 'u', block_time: 't', sender: 'addr', reserve_address: 'addr', amount: 'u', attribution: 'e:attribution', issued_at: 't' },
  'yapbet.grant-receipt/1': { operator_id: 'op', chain_id: 'chain', account: 'm', receipt_id: 'id', grant_id: 'id', kind: 'e:grantkind',
    amount: 'u', issued_at: 't' },
  'yapbet.withdrawal-receipt/1': { operator_id: 'op', chain_id: 'chain', account: 'm', receipt_id: 'id', withdrawal_id: 'id',
    stage: 'e:wstage', to_address: 'addr', from_address: 'addr?', gross: 'u', net: 'u', fee: 'u', returned: 'u', tx_id: 'h?',
    height: 'u?', block_time: 't?', requested_at: 't', issued_at: 't' },
  'yapbet.anchor-leaf/1': { anchor_key: 'h', index: 'u', entry_hash: 'h' },
  'yapbet.anchor/1': { operator_id: 'op', chain_id: 'chain', anchor_address: 'addr', period: 'u', as_of: 't', leaf_count: 'u', root: 'h',
    memo: 'hexb', prev_anchor_hash: 'h?', signed_at: 't' },
  'yapbet.anchor-proof/1': { anchor: 'env:yapbet.anchor/1', tx_id: 'h?', leaf: 'r:yapbet.anchor-leaf/1?', leaf_index: 'u?', path: 'L:h' },
  'yapbet.reserve-report/1': { operator_id: 'op', chain_id: 'chain', period: 'u', height: 'u', block_time: 't', as_of: 't',
    reserves: 'L:o:reserve', reserve_total: 'u', liabilities: 'o:liabilities', liabilities_total: 'u', operator_fees: 'u',
    grant_budget: 'u', operator_equity: 'i', balances_root: 'h', balances_tree_size: 'u', prev_report_hash: 'h?', signed_at: 't' },
  'yapbet.addresses/1': { operator_id: 'op', chain_id: 'chain', genesis_hash: 'h', addresses: 'L:o:pubaddr', valid_from: 't',
    prev_publication_hash: 'h?' },
  'yapbet.balance-line/1': { operator_id: 'op', period: 'u', account: 'm', available: 'u', in_play: 'u', pending_withdrawal: 'u',
    total: 'u', salt: 'h' },
  'yapbet.balance-statement/1': { report: 'env:yapbet.reserve-report/1', line: 'r:yapbet.balance-line/1', leaf_index: 'u',
    tree_size: 'u', path: 'L:h' },
};
const LEAF = 'r:yapbet.prediction-leaf/1';
const PAYLOADS = {
  COMMUNITY_CREATED: { owner: 'm', operator_id: 'op', key_id: 'h', policy: 'r:yapbet.policy/1' },
  POLICY_CHANGED: { changed_by: 'm', policy: 'r:yapbet.policy/1' },
  INVITATION_CREATED: { invitation_id: 'id', created_by: 'm', expires_at: 't', max_uses: 'u' },
  INVITATION_REVOKED: { invitation_id: 'id', revoked_by: 'm' },
  MEMBER_JOINED: { member: 'm', role: 'e:role', invitation_id: 'id?' },
  MEMBER_LEFT: { member: 'm' },
  MEMBER_REMOVED: { member: 'm', removed_by: 'm' },
  ROLE_CHANGED: { member: 'm', old_role: 'e:role', new_role: 'e:role', changed_by: 'm' },
  COMMUNITY_CLOSED: { closed_by: 'm' },
  KEY_ROTATED: { rotation: 'r:yapbet.key-rotation/1', old_key_signature: 'sig', new_key_signature: 'sig' },
  MARKET_OPENED: { market_id: 'id', rules_hash: 'h', visibility: 'e:visibility', creator: 'm', resolver: 'm', close_at: 't' },
  RULES_CLARIFIED: { market_id: 'id', rules_version: 'u', prev_hash: 'h', clarification_hash: 'h' },
  PREDICTION_ACCEPTED: { leaf: LEAF },
  FORECAST_REVISED: { leaf: LEAF },
  MARKET_CLOSED: { checkpoint: 'r:yapbet.prediction-set/1' },
  RESOLUTION_PROPOSED: { market_id: 'id', proposer: 'm', proposer_role: 'e:proposer_role', outcome: 'e:proposal', event_time: 't?',
    evidence_hashes: 'L:h', window_ends_at: 't' },
  DISPUTE_OPENED: { market_id: 'id', dispute_id: 'id', claimant: 'm', claim_hash: 'h' },
  DISPUTE_JOINED: { market_id: 'id', dispute_id: 'id', claimant: 'm', claim_hash: 'h' },
  DISPUTE_DECIDER_ASSIGNED: { market_id: 'id', dispute_id: 'id', step: 'e:dstep', decider: 'm?', deadline: 't' },
  DISPUTE_DECIDED: { market_id: 'id', dispute_id: 'id', decided_by: 'e:decided_by', decider: 'm?', decision: 'e:decision',
    outcome: 'e:proposal', event_time: 't?', votes: 'L:o:vote', tally: 'o:tally?', votes_root: 'h?', reason_hash: 'h?' },
  MARKET_SETTLED: { resolution: 'r:yapbet.resolution/1', settlement: 'r:yapbet.settlement/1', checkpoint: 'r:yapbet.prediction-set/1?',
    lines: 'L:r:yapbet.payout-line/1' },
  MODERATION_ACTION: { case_id: 'id', target_type: 'e:modtarget', target_id: 's', action: 'e:modaction', reason_code: 'code' },
  OPERATOR_NOTICE: { notice_id: 'id', kind: 'e:notice', valid_through: 'o:pos?', reference_hash: 'h?', detail_hash: 'h?' },
  BALANCE_CORRECTED: { correction_id: 'id', member: 'm', amount: 'u', reason_hash: 'h', ref: 'o:pos?' },
  CHALLENGE_CREATED: { challenge_id: 'id', terms_hash: 'h', proposer: 'm', opponent: 'm', arbiter: 'm?', proposer_side: 'e:side',
    a: 'u', c: 'u', accept_deadline: 't', close_at: 't' },
  CHALLENGE_ACCEPTED: { challenge_id: 'id', accepted: 'u', matched: 'u', released: 'u' },
  CHALLENGE_DECLINED: { challenge_id: 'id', released: 'u' },
  CHALLENGE_WITHDRAWN: { challenge_id: 'id', released: 'u' },
  CHALLENGE_EXPIRED: { challenge_id: 'id', released: 'u' },
  CHALLENGE_CANCELLED: { challenge_id: 'id', refund_proposer: 'u', refund_opponent: 'u' },
  CHALLENGE_CLOSED: { challenge_id: 'id' },
  CHALLENGE_OUTCOME_PROPOSED: { challenge_id: 'id', proposer: 'm', outcome: 'e:proposal', event_time: 't?', evidence_hashes: 'L:h',
    window_ends_at: 't' },
  CHALLENGE_DISPUTED: { challenge_id: 'id', disputed_by: 'm', claim_hash: 'h', decider: 'm?', agreement_deadline: 't?' },
  CHALLENGE_DECIDER_ASSIGNED: { challenge_id: 'id', decider: 'm', decider_deadline: 't' },
  CHALLENGE_SETTLED: { challenge_id: 'id', outcome: 'e:outcome', decided_by: 'e:hdecided_by', decision: 'e:decision?',
    void_cause: 'e:void?', payout_proposer: 'u', payout_opponent: 'u' },
};
ENUMS.logtype = Object.keys(PAYLOADS);
const DOCS = ['yapbet.policy/1', 'yapbet.rules/1', 'yapbet.clarification/1', 'yapbet.evidence/1', 'yapbet.challenge-terms/1'];

function validTime(v) {
  const [Y, Mo, D, h, mi, s] = [v.slice(0, 4), v.slice(5, 7), v.slice(8, 10), v.slice(11, 13), v.slice(14, 16), v.slice(17, 19)].map(Number);
  const d = new Date(Date.UTC(Y, Mo - 1, D, h, mi, s));
  return d.getUTCFullYear() === Y && d.getUTCMonth() === Mo - 1 && d.getUTCDate() === D && d.getUTCHours() === h &&
    d.getUTCMinutes() === mi && d.getUTCSeconds() === s;
}
function checkValue(v, t, path) {
  const nullable = t.endsWith('?');
  if (nullable) t = t.slice(0, -1);
  if (v === null) { if (nullable) return; fail('E_BAD_VALUE', `${path} is null`); }
  if (t === 's') {
    if (typeof v !== 'string' || v.length === 0 || [...v].length > 4000) fail('E_BAD_VALUE', path);
  } else if (t in ATOM) {
    if (typeof v !== 'string' || !ATOM[t].test(v)) fail('E_BAD_VALUE', path);
    if ((t === 'u' || t === 'i') && (BigInt(v) > 2n ** 63n - 1n || BigInt(v) < -(2n ** 63n - 1n))) fail('E_BAD_VALUE', path);
    if (t === 'addr' && addressToAccountId(v) === null) fail('E_BAD_VALUE', `${path}: address`);
    if (t === 't' && !validTime(v)) fail('E_BAD_VALUE', path);
  } else if (t === 'b') { if (typeof v !== 'boolean') fail('E_BAD_VALUE', path); }
  else if (t.startsWith('e:')) { if (!ENUMS[t.slice(2)].includes(v)) fail('E_BAD_VALUE', path); }
  else if (t.startsWith('L:')) { if (!Array.isArray(v)) fail('E_BAD_VALUE', path); v.forEach((x, k) => checkValue(x, t.slice(2), `${path}[${k}]`)); }
  else if (t.startsWith('r:')) checkRecord(v, t.slice(2), path);
  else if (t.startsWith('o:')) checkFields(v, OBJ[t.slice(2)], path);
  else if (t.startsWith('env:')) checkEnvelope(v, t.slice(4), path);
  else if (t === 'item' || t === 'leafitem' || t === 'doc') {
    const allowed = t === 'doc' ? DOCS : ['yapbet.prediction-leaf/1', 'yapbet.vote/1', ...(t === 'item' ? ['yapbet.payout-line/1'] : [])];
    const sch = isObj(v) ? v.schema : undefined;
    if (!allowed.includes(sch)) fail('E_SCHEMA_MISMATCH', path);
    checkRecord(v, sch, path);
  } else if (t === 'logitem') checkLogItem(v, path);
  else throw new Error(`type ${t}`);
}
const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
function checkKeys(obj, names, path) {
  if (!isObj(obj)) fail('E_BAD_VALUE', path);
  const extra = Object.keys(obj).filter((k) => !names.includes(k)).sort();
  if (extra.length) fail('E_UNKNOWN_FIELD', `${path}.${extra[0]}`);
  const missing = names.filter((k) => !(k in obj));
  if (missing.length) fail('E_MISSING_FIELD', `${path}.${missing[0]}`);
}
function checkFields(obj, spec, path) {
  checkKeys(obj, Object.keys(spec), path);
  for (const [k, t] of Object.entries(spec)) if (t !== 'const') checkValue(obj[k], t, `${path}.${k}`);
}
function checkRecord(obj, schema, path = '$') {
  if (!isObj(obj) || obj.schema !== schema) fail('E_SCHEMA_MISMATCH', `${path} expected ${schema}`);
  checkFields(obj, { schema: 'const', ...RECORDS[schema] }, path);
  if (schema === 'yapbet.prediction-leaf/1') {
    if ((obj.seq === null) !== (obj.visibility === 'NAMES_HIDDEN')) fail('E_BAD_VALUE', `${path} seq iff OPEN`);
    if (obj.kind === 'PREDICTION') { if (obj.side === null || obj.stake === null || obj.stake === '0') fail('E_BAD_VALUE', `${path} prediction`); }
    else if (obj.side !== null || obj.stake !== null) fail('E_BAD_VALUE', `${path} revision`);
  } else if (schema === 'yapbet.receipt/1') {
    const market = ['PREDICTION', 'FORECAST_REVISION', 'VOTE'].includes(obj.kind);
    if (market !== (obj.item_type === 'MARKET')) fail('E_BAD_VALUE', `${path} kind/item_type`);
    if (market) {
      if (obj.leaf === null || obj.leaf_hash === null || obj.party_probability !== null) fail('E_BAD_VALUE', path);
      if ((obj.kind === 'VOTE') !== (obj.leaf.schema === 'yapbet.vote/1')) fail('E_BAD_VALUE', `${path} kind/leaf schema`);
    }
    else if (obj.leaf !== null || obj.leaf_hash !== null || obj.log_entry === null) fail('E_BAD_VALUE', path);
  } else if (schema === 'yapbet.prediction-set/1' || schema === 'yapbet.settlement/1') {
    const hidden = obj.visibility === 'NAMES_HIDDEN';
    const inline = schema === 'yapbet.prediction-set/1' ? ['leaf_count', 'total_yes', 'total_no'] : ['total', 'eligible_total', 'late_refund_total', 'residual', 'line_count'];
    if (inline.some((k) => (obj[k] === null) !== hidden) || (obj.totals_commitment === null) === hidden) fail('E_BAD_VALUE', `${path} totals`);
    if (schema === 'yapbet.settlement/1') {
      for (const k of ['winning_pool', 'losing_pool']) {
        if (hidden ? obj[k] !== null : (obj[k] === null) !== (obj.kind === 'EVENT_VOID')) fail('E_BAD_VALUE', `${path} ${k}`);
      }
    }
  } else if (schema === 'yapbet.key-rotation/1') {
    if ((obj.reason === 'COMPROMISE') !== (obj.compromised_since !== null)) fail('E_BAD_VALUE', path);
  } else if (schema === 'yapbet.payout-line/1') {
    if ((obj.first_seq === null) !== (obj.visibility === 'NAMES_HIDDEN')) fail('E_BAD_VALUE', `${path} first_seq iff OPEN`);
  } else if (schema === 'yapbet.deposit-receipt/1' || schema === 'yapbet.grant-receipt/1') {
    if (obj.amount === '0') fail('E_BAD_VALUE', `${path} amount`);
  } else if (schema === 'yapbet.withdrawal-receipt/1') {
    const fin = obj.stage === 'FINAL';
    if (['from_address', 'tx_id', 'height', 'block_time'].some((k) => (obj[k] === null) === fin)) fail('E_BAD_VALUE', `${path} chain fields`);
    const [g, n, f, r] = ['gross', 'net', 'fee', 'returned'].map((k) => BigInt(obj[k]));
    const ok = obj.stage === 'REQUESTED' ? r === 0n && g === n + f : fin ? g === n + f + r : r === g && g === n + f;
    if (n < 1n || !ok || obj.issued_at < obj.requested_at) fail('E_BAD_VALUE', `${path} amounts`);
  } else if (schema === 'yapbet.anchor/1') {
    if (obj.as_of !== periodEnd(obj.period) || obj.signed_at < obj.as_of) fail('E_BAD_VALUE', `${path} as_of/signed_at`);
  } else if (schema === 'yapbet.anchor-proof/1') {
    if ((obj.leaf === null) !== (obj.leaf_index === null) || (obj.leaf === null && obj.path.length > 0)) fail('E_BAD_VALUE', path);
  } else if (schema === 'yapbet.reserve-report/1') {
    const addrs = obj.reserves.map((r) => r.address);
    const sorted = [...addrs].sort();
    const rt = obj.reserves.reduce((a, r) => a + BigInt(r.balance), 0n);
    const lt = Object.values(obj.liabilities).reduce((a, x) => a + BigInt(x), 0n);
    if (addrs.length === 0 || new Set(addrs).size !== addrs.length || addrs.some((a, k) => a !== sorted[k]) || obj.reserve_total !== String(rt) ||
        obj.liabilities_total !== String(lt) || obj.signed_at < obj.as_of ||
        rt !== lt + BigInt(obj.operator_fees) + BigInt(obj.grant_budget) + BigInt(obj.operator_equity)) fail('E_BAD_VALUE', `${path} arithmetic`);
    if (!isPadded(obj.balances_tree_size)) fail('E_PADDING_INVALID', `${path} balances_tree_size`);
  } else if (schema === 'yapbet.addresses/1') {
    const addrs = obj.addresses.map((a) => a.address), roles = obj.addresses.map((a) => a.role);
    const sorted = [...new Set(addrs)].sort();
    if (sorted.length !== addrs.length || addrs.some((a, k) => a !== sorted[k]) || roles.filter((r) => r === 'ANCHOR').length !== 1 ||
        !roles.includes('HOT')) fail('E_BAD_VALUE', `${path} addresses`);
  } else if (schema === 'yapbet.balance-line/1') {
    if (BigInt(obj.total) !== BigInt(obj.available) + BigInt(obj.in_play) + BigInt(obj.pending_withdrawal)) fail('E_BAD_VALUE', `${path} total`);
  }
  if (schema === 'yapbet.prediction-set/1' || schema === 'yapbet.settlement/1') {
    const [sz, cnt] = schema === 'yapbet.prediction-set/1' ? ['tree_size', 'leaf_count'] : ['output_tree_size', 'line_count'];
    if (obj.visibility === 'OPEN') { if (obj[sz] !== obj[cnt]) fail('E_BAD_VALUE', `${path} ${sz}`); }
    else if (!isPadded(obj[sz])) fail('E_PADDING_INVALID', `${path} ${sz}`);
  }
}
// padded size (section 7.1): a power of two, at least 8
const isPadded = (v) => { const n = BigInt(v); return n >= 8n && (n & (n - 1n)) === 0n; };
const paddedSize = (n) => { let p = 8; while (p < n) p *= 2; return p; };
function periodEnd(period) {
  const ms = (BigInt(period) + 1n) * 86400000n;
  if (ms > 253402300799999n) fail('E_BAD_VALUE', 'period out of range');
  return new Date(Number(ms)).toISOString().replace(/\.(\d{3})Z$/, '.$1000Z');
}
function checkEnvelope(env, schema, path = '$') {
  checkKeys(env, ['record', 'key_id', 'signature'], path);
  checkRecord(env.record, schema, `${path}.record`);
  checkValue(env.key_id, 'h', `${path}.key_id`);
  checkValue(env.signature, 'sig', `${path}.signature`);
}
function checkLogItem(it, path) {
  checkKeys(it, ['entry', 'payload'], path);
  checkRecord(it.entry, 'yapbet.log-entry/1', `${path}.entry`);
  if (it.payload !== null) checkFields(it.payload, PAYLOADS[it.entry.type], `${path}.payload`);
}

// ---------------------------------------------------------------------------------------------------------
// Merkle tree (RFC 9162 section 2.1)
// ---------------------------------------------------------------------------------------------------------
const split = (n) => { let k = 1; while (k * 2 < n) k *= 2; return k; };
function mth(ds) {
  if (ds.length === 0) return sha(Buffer.alloc(0));
  if (ds.length === 1) return sha(Buffer.from([0]), ds[0]);
  const k = split(ds.length);
  return sha(Buffer.from([1]), mth(ds.slice(0, k)), mth(ds.slice(k)));
}
function merkleVerify(index, size, itemHash, path, root) {
  if (index >= size) return false;
  let fn = index, sn = size - 1, r = sha(Buffer.from([0]), itemHash);
  for (const p of path) {
    if (sn === 0) return false;
    if ((fn & 1) === 1 || fn === sn) {
      r = sha(Buffer.from([1]), p, r);
      if ((fn & 1) === 0) while ((fn & 1) === 0 && fn !== 0) { fn >>= 1; sn >>= 1; }
    } else r = sha(Buffer.from([1]), r, p);
    fn >>= 1; sn >>= 1;
  }
  return sn === 0 && r.equals(root);
}

// ---------------------------------------------------------------------------------------------------------
// Settlement: binary pari-mutuel, zero rake, largest-remainder residual (M0.2 rules), BigInt arithmetic
// ---------------------------------------------------------------------------------------------------------
function settle(leaves, outcome, eventTime) {
  // accounting-invariants.md section 5.2
  const isVoid = outcome === 'INVALID' || outcome === 'CANCELLED';
  const cutoff = isVoid ? null : eventTime;
  const parts = new Map();
  for (const lf of [...leaves].sort((a, b) => Number(a.seq) - Number(b.seq))) {
    if (lf.kind !== 'PREDICTION') continue;
    if (!parts.has(lf.participant)) parts.set(lf.participant, { side: lf.side, stake: 0n, late: 0n, first: BigInt(lf.seq), firstElig: null });
    const p = parts.get(lf.participant); const st = BigInt(lf.stake);
    p.stake += st;
    if (cutoff !== null && lf.accepted_at >= cutoff) p.late += st;
    else if (p.firstElig === null) p.firstElig = BigInt(lf.seq);
  }
  const pool = { YES: 0n, NO: 0n };
  for (const p of parts.values()) pool[p.side] += p.stake - p.late;
  const T = pool.YES + pool.NO;
  const payout = new Map([...parts].map(([k, p]) => [k, p.stake - p.late]));
  const share = new Map([...parts].map(([k]) => [k, 0n]));
  let W = 0n, L = 0n, residual = 0n, kind, reason;
  if (isVoid) { kind = 'EVENT_VOID'; reason = outcome; }
  else if (T === 0n) { kind = 'NO_STAKES'; reason = 'NO_STAKES'; }
  else {
    W = pool[outcome]; L = T - W;
    if (W === 0n) { kind = 'ONE_SIDED_REFUND'; reason = 'NO_WINNING_STAKE'; }
    else if (L === 0n) { kind = 'ONE_SIDED_REFUND'; reason = 'NO_LOSING_STAKE'; }
    else {
      kind = 'WINNER'; reason = 'WINNER';
      const rems = []; let distributed = 0n;
      for (const [pid, p] of parts) {
        const elig = p.stake - p.late; payout.set(pid, 0n);
        if (p.side === outcome && elig > 0n) {
          const q = (T * elig) / W;
          payout.set(pid, q); distributed += q; rems.push({ r: (T * elig) % W, first: p.firstElig, pid });
        }
      }
      residual = T - distributed;
      rems.sort((a, b) => (a.r !== b.r ? (a.r > b.r ? -1 : 1) : a.first !== b.first ? (a.first < b.first ? -1 : 1) : a.pid < b.pid ? -1 : a.pid > b.pid ? 1 : 0));
      for (const x of rems.slice(0, Number(residual))) { payout.set(x.pid, payout.get(x.pid) + 1n); share.set(x.pid, 1n); }
    }
  }
  let total = 0n, late = 0n;
  for (const p of parts.values()) { total += p.stake; late += p.late; }
  const summary = { kind, reason, scored: kind !== 'EVENT_VOID', total: String(total), eligible_total: String(T), late_refund_total: String(late),
    winning_pool: isVoid ? null : String(W), losing_pool: isVoid ? null : String(L), residual: String(residual) };
  const lines = [...parts].sort((a, b) => (a[1].first < b[1].first ? -1 : 1)).map(([pid, p]) => ({
    participant: pid, side: p.side, stake_total: String(p.stake), eligible_stake: String(p.stake - p.late), late_refund: String(p.late),
    payout: String(payout.get(pid)), residual_share: String(share.get(pid)), amount: String(payout.get(pid) + p.late), first_seq: String(p.first) }));
  return { summary, lines };
}

// ---------------------------------------------------------------------------------------------------------
// Verification procedures (canonical-formats.md section 10)
// ---------------------------------------------------------------------------------------------------------
class Timeline {
  constructor(root) {
    checkFields(root, { key_id: 'h', public_key: 'h', activated_at: 't' }, '$.trust.root_key');
    if (keyIdOf(root.public_key) !== root.key_id) fail('E_ROTATION_INVALID', 'root key id');
    this.keys = [{ key_id: root.key_id, public_key: root.public_key, activated_at: root.activated_at, retired_at: null, distrust_from: null, introduced_by: null }];
    this.applied = new Set();
  }
  get(kid) { return this.keys.find((k) => k.key_id === kid) ?? null; }
  apply(p, path) {
    const rot = p.rotation; const rh = rhash(rot); const rhx = rh.toString('hex');
    if (this.applied.has(rhx)) return;
    const cur = this.keys[this.keys.length - 1];
    const ok = rot.old_key_id === cur.key_id && keyIdOf(rot.new_public_key) === rot.new_key_id && this.get(rot.new_key_id) === null &&
      rot.effective_at > cur.activated_at &&
      (rot.compromised_since === null || (cur.activated_at <= rot.compromised_since && rot.compromised_since <= rot.effective_at)) &&
      edOk(cur.public_key, p.old_key_signature, signedBytes(cur.key_id, rh)) &&
      edOk(rot.new_public_key, p.new_key_signature, signedBytes(rot.new_key_id, rh));
    if (!ok) fail('E_ROTATION_INVALID', path);
    cur.retired_at = rot.effective_at; cur.distrust_from = rot.compromised_since;
    this.keys.push({ key_id: rot.new_key_id, public_key: rot.new_public_key, activated_at: rot.effective_at, retired_at: null, distrust_from: null, introduced_by: rhx });
    this.applied.add(rhx);
  }
  verify(env, t) {
    const k = this.get(env.key_id);
    if (k === null) fail('E_UNKNOWN_KEY', env.key_id);
    if (!edOk(k.public_key, env.signature, signedBytes(k.key_id, rhash(env.record)))) fail('E_SIGNATURE_INVALID');
    if (t < k.activated_at) fail('E_KEY_NOT_ACTIVE');
    if (k.distrust_from !== null && t >= k.distrust_from) fail('E_KEY_COMPROMISED');
    if (k.retired_at !== null && t >= k.retired_at) fail('E_KEY_ROTATED_OUT');
    return k;
  }
}
function buildTimeline(trust) {
  const tl = new Timeline(trust.root_key);
  (trust.rotations ?? []).forEach((rp, k) => { checkFields(rp, PAYLOADS.KEY_ROTATED, `$.trust.rotations[${k}]`); tl.apply(rp, `$.trust.rotations[${k}]`); });
  return tl;
}

function receiptCore(env, tl, expect) {
  checkEnvelope(env, 'yapbet.receipt/1');
  const rec = env.record;
  tl.verify(env, rec.issued_at);
  if (rec.leaf !== null) {
    const lf = rec.leaf;
    if (rhash(lf).toString('hex') !== rec.leaf_hash) fail('E_HASH_MISMATCH', 'leaf_hash');
    if (lf.community_id !== rec.community_id || lf.market_id !== rec.item_id) fail('E_CONTEXT_MISMATCH', 'leaf binding');
    if (lf.schema === 'yapbet.vote/1') {
      if (lf.cast_at !== rec.issued_at || lf.voter !== rec.recipient || rec.log_entry !== null) fail('E_BAD_VALUE', 'vote receipt');
    } else if (lf.kind !== rec.kind || lf.accepted_at !== rec.issued_at) fail('E_BAD_VALUE', 'leaf kind/time');
    else if (lf.visibility === 'OPEN') {
      if (rec.log_entry === null || !same(rec.head, rec.log_entry) || lf.participant !== rec.recipient) fail('E_BAD_VALUE', 'open receipt');
    } else if (rec.log_entry !== null) fail('E_BAD_VALUE', 'names-hidden receipt has no log entry');
  }
  if (rec.community_id !== expect.community_id || rec.item_id !== expect.item_id) fail('E_CONTEXT_MISMATCH', 'expected context');
  if (expect.recipient != null && rec.recipient !== expect.recipient) fail('E_CONTEXT_MISMATCH', 'recipient');
  return rhash(rec).toString('hex');
}

function walkCommunity(v, community, path) {
  if (Array.isArray(v)) v.forEach((x, k) => walkCommunity(x, community, `${path}[${k}]`));
  else if (isObj(v)) {
    if ('community_id' in v && v.community_id !== community) fail('E_CONTEXT_MISMATCH', path);
    for (const [k, x] of Object.entries(v)) walkCommunity(x, community, `${path}.${k}`);
  }
}

function logCore(items, heads, start, community, tl) {
  if (!Array.isArray(items) || !Array.isArray(heads)) fail('E_BAD_VALUE', 'entries/heads');
  let prev = start.prev_hash, expect = Number(start.index), lastT = null;
  const hashes = new Map(), rotIndex = new Map();
  items.forEach((it, k) => {
    const path = `$.entries[${k}]`;
    checkLogItem(it, path);
    const e = it.entry, p = it.payload;
    if (e.community_id !== community) fail('E_CONTEXT_MISMATCH', path);
    if (Number(e.index) !== expect) fail('E_CHAIN_INDEX', `${path}: expected ${expect}`);
    if (e.prev_hash !== prev) fail('E_CHAIN_LINK', path);
    if (lastT !== null && e.logged_at < lastT) fail('E_TIME_ORDER', path);
    if (p === null) { if (e.type === 'KEY_ROTATED') fail('E_BAD_VALUE', `${path}: KEY_ROTATED payload withheld`); }
    else {
      if (payloadHash(p).toString('hex') !== e.payload_hash) fail('E_HASH_MISMATCH', `${path}.payload`);
      walkCommunity(p, community, `${path}.payload`);
      if (e.type === 'KEY_ROTATED') {
        if (p.rotation.effective_at > e.logged_at || p.rotation.operator_id !== OPERATOR_ID) fail('E_ROTATION_INVALID', path);
        const old = p.rotation.old_key_id;
        tl.apply(p, path);
        if (!rotIndex.has(old)) rotIndex.set(old, expect);
      }
    }
    const h = rhash(e).toString('hex');
    hashes.set(expect, h); prev = h; lastT = e.logged_at; expect += 1;
  });
  let verifiedTo = null;
  heads.forEach((env, k) => {
    const path = `$.heads[${k}]`;
    checkEnvelope(env, 'yapbet.head/1', path);
    const r = env.record;
    if (r.community_id !== community) fail('E_CONTEXT_MISMATCH', path);
    tl.verify(env, r.signed_at);
    const idx = Number(r.index);
    if (rotIndex.has(env.key_id) && idx >= rotIndex.get(env.key_id)) fail('E_KEY_ROTATED_OUT', `${path}: index after rotation`);
    if (hashes.get(idx) !== r.entry_hash) fail('E_HEAD_MISMATCH', path);
    verifiedTo = verifiedTo === null ? idx : Math.max(verifiedTo, idx);
  });
  return { res: { verified_to: verifiedTo === null ? null : String(verifiedTo), last_entry_hash: prev }, hashes };
}

function inclusionCore(proof, rootHex, expect) {
  checkRecord(proof, 'yapbet.inclusion-proof/1');
  const item = proof.item;
  const want = { PREDICTION_SET: 'yapbet.prediction-leaf/1', PAYOUT_LINES: 'yapbet.payout-line/1', VOTES: 'yapbet.vote/1' }[proof.tree];
  if (item.schema !== want) fail('E_SCHEMA_MISMATCH', 'proof item');
  if (proof.tree !== expect.tree || proof.community_id !== expect.community_id || proof.market_id !== expect.market_id ||
      item.community_id !== proof.community_id || item.market_id !== proof.market_id ||
      (expect.visibility != null && item.visibility !== expect.visibility)) fail('E_CONTEXT_MISMATCH', 'proof context');
  const idx = Number(proof.leaf_index), size = Number(proof.tree_size);
  if (item.visibility === 'NAMES_HIDDEN') {
    // D46: a names-hidden tree is padded; only the padded size is ever published
    if (!isPadded(proof.tree_size) || (expect.tree_size != null && proof.tree_size !== expect.tree_size)) fail('E_PADDING_INVALID', 'padded size');
  } else {
    if (proof.tree === 'PREDICTION_SET' && idx !== Number(item.seq) - 1) fail('E_MERKLE_PROOF_INVALID', 'leaf_index != seq - 1');
    if (expect.tree_size != null && size !== Number(expect.tree_size)) fail('E_MERKLE_PROOF_INVALID', 'tree_size');
  }
  const ih = rhash(item);
  if (!merkleVerify(idx, size, ih, proof.path.map((p) => Buffer.from(p, 'hex')), Buffer.from(rootHex, 'hex'))) fail('E_MERKLE_PROOF_INVALID');
  return { item_hash: ih.toString('hex') };
}

function settlementCore(rules, leaves, cp, res, st, lines) {
  checkRecord(rules, 'yapbet.rules/1', '$.rules');
  leaves.forEach((lf, k) => checkRecord(lf, 'yapbet.prediction-leaf/1', `$.leaves[${k}]`));
  checkRecord(cp, 'yapbet.prediction-set/1', '$.checkpoint');
  checkRecord(res, 'yapbet.resolution/1', '$.resolution');
  checkRecord(st, 'yapbet.settlement/1', '$.settlement');
  lines.forEach((ln, k) => checkRecord(ln, 'yapbet.payout-line/1', `$.lines[${k}]`));
  for (const r of [...leaves, cp, res, st, ...lines]) {
    if (r.community_id !== rules.community_id || r.market_id !== rules.market_id) fail('E_CONTEXT_MISMATCH', r.schema);
  }
  if (!(rules.visibility === 'OPEN' && cp.visibility === 'OPEN' && st.visibility === 'OPEN')) fail('E_BAD_VALUE', 'OPEN market required');
  const sorted = [...leaves].sort((a, b) => Number(a.seq) - Number(b.seq));
  if (sorted.some((x, k) => Number(x.seq) !== k + 1)) fail('E_CHECKPOINT_MISMATCH', 'seq not contiguous');
  if (sorted.some((x) => x.accepted_at >= rules.close_at)) fail('E_CHECKPOINT_MISMATCH', 'accepted after close');
  if (cp.totals_commitment !== null) fail('E_BAD_VALUE', 'OPEN checkpoint');
  const sum = (side) => sorted.filter((x) => x.kind === 'PREDICTION' && x.side === side).reduce((a, x) => a + BigInt(x.stake), 0n);
  if (cp.root !== mth(sorted.map(rhash)).toString('hex') || cp.leaf_count !== String(sorted.length) || cp.total_yes !== String(sum('YES')) ||
      cp.total_no !== String(sum('NO')) || cp.rules_hash !== rhash(rules).toString('hex')) fail('E_CHECKPOINT_MISMATCH');
  const cph = rhash(cp).toString('hex'), rsh = rhash(res).toString('hex');
  if (res.checkpoint_hash !== cph || st.checkpoint_hash !== cph || st.resolution_hash !== rsh || st.outcome !== res.outcome ||
      st.event_time !== res.event_time || st.void_cause !== res.void_cause) fail('E_SETTLEMENT_MISMATCH', 'references');
  const { summary, lines: want } = settle(sorted, res.outcome, res.event_time);
  for (const k of ['kind', 'reason', 'scored']) if (st[k] !== summary[k]) fail('E_SETTLEMENT_MISMATCH', k);
  for (const k of ['total', 'eligible_total', 'late_refund_total', 'winning_pool', 'losing_pool', 'residual']) {
    if (st[k] !== summary[k]) fail('E_SETTLEMENT_MISMATCH', k);
  }
  if (st.rake_bps !== '0' || st.line_count !== String(lines.length) || lines.length !== want.length) fail('E_SETTLEMENT_MISMATCH', 'line_count/rake');
  want.forEach((w, k) => {
    for (const f of Object.keys(w)) if (lines[k][f] !== w[f]) fail('E_SETTLEMENT_MISMATCH', `line ${w.participant}`);
    if (lines[k].visibility !== 'OPEN') fail('E_SETTLEMENT_MISMATCH', 'line visibility');
  });
  if (st.output_root !== mth(lines.map(rhash)).toString('hex')) fail('E_SETTLEMENT_MISMATCH', 'output_root');
  return { output_root: st.output_root, kind: st.kind };
}

function keysetCore(env, tl) {
  checkEnvelope(env, 'yapbet.key-set/1', '$.key_set');
  const rec = env.record;
  if (rec.operator_id !== OPERATOR_ID) fail('E_CONTEXT_MISMATCH', 'operator_id');
  tl.verify(env, rec.issued_at);
  const want = [];
  for (const k of tl.keys) {
    if (k.activated_at > rec.issued_at) continue;
    const retired = k.retired_at !== null && k.retired_at <= rec.issued_at ? k.retired_at : null;
    const status = k.distrust_from !== null && retired ? 'COMPROMISED' : retired ? 'RETIRED' : 'ACTIVE';
    want.push({ key_id: k.key_id, algorithm: 'ED25519', public_key: k.public_key, purpose: 'LOG_SIGNING', status, activated_at: k.activated_at,
      retired_at: retired, compromised_since: retired ? k.distrust_from : null, introduced_by: k.introduced_by });
  }
  if (!same(rec.keys, want)) fail('E_KEYSET_MISMATCH');
  return { active_key_id: want.find((k) => k.status === 'ACTIVE').key_id };
}

function exportCore(b, tl) {
  checkRecord(b, 'yapbet.export/1');
  const cid = b.community_id, me = b.member;
  const { res, hashes } = logCore(b.log, b.heads, { index: '0', prev_hash: ZERO32 }, cid, tl);
  if (res.verified_to === null || Number(res.verified_to) !== b.log.length - 1) fail('E_HEAD_MISMATCH', 'log not covered by a signed head');
  keysetCore(b.key_set, tl);
  // section 9: deterministic bundle (canonical order; exported_at = latest time covered)
  const ordered = (keys, cmp) => keys.every((k, i) => i === 0 || cmp(keys[i - 1], k) < 0);
  const lex = (a, b) => { for (let i = 0; i < a.length; i++) { if (a[i] < b[i]) return -1; if (a[i] > b[i]) return 1; } return 0; };
  const times = [...b.log.map((it) => it.entry.logged_at), ...b.heads.map((h) => h.record.signed_at), ...b.receipts.map((e) => e.record.issued_at)];
  if (!ordered(b.heads.map((h) => [BigInt(h.record.index)]), lex) || !ordered(b.receipts.map((e) => [e.record.issued_at, e.record.receipt_id]), lex) ||
      !ordered(b.proofs.map((p) => [p.tree, p.market_id, BigInt(p.leaf_index)]), lex) ||
      !ordered(b.documents.map((d) => [rhash(d).toString('hex')]), lex) || b.exported_at !== times.reduce((a, x) => (x > a ? x : a)))
    fail('E_NOT_CANONICAL', 'export order');
  const opened = new Map(), closed = new Map(), settled = new Map(), leavesBy = new Map(), votesRoots = new Map();
  for (const { entry: e, payload: p } of b.log) {
    if (p === null) continue;
    const idx = Number(e.index);
    if (e.type === 'MARKET_OPENED') opened.set(p.market_id, { idx, p });
    else if (e.type === 'MARKET_CLOSED') closed.set(p.checkpoint.market_id, { idx, cp: p.checkpoint });
    else if (e.type === 'MARKET_SETTLED') settled.set(p.settlement.market_id, { idx, p });
    else if (e.type === 'DISPUTE_DECIDED' && p.votes_root !== null) votesRoots.set(p.dispute_id, p.votes_root);
    else if (e.type === 'PREDICTION_ACCEPTED' || e.type === 'FORECAST_REVISED') {
      if (!leavesBy.has(p.leaf.market_id)) leavesBy.set(p.leaf.market_id, []);
      leavesBy.get(p.leaf.market_id).push({ idx, leaf: p.leaf });
    }
  }
  const rulesDocs = new Map();
  b.documents.forEach((d, k) => {
    if (d.community_id !== cid) fail('E_CONTEXT_MISMATCH', `$.documents[${k}]`);
    if (d.schema === 'yapbet.rules/1') {
      const o = opened.get(d.market_id);
      if (!o || o.p.rules_hash !== rhash(d).toString('hex')) fail('E_HASH_MISMATCH', `$.documents[${k}]`);
      rulesDocs.set(d.market_id, d);
    }
  });
  const myLeaves = new Map();
  b.receipts.forEach((env, k) => {
    const rec = env.record;
    receiptCore(env, tl, { community_id: cid, item_id: rec.item_id, recipient: me });
    for (const ref of [rec.log_entry, rec.head]) {
      if (ref !== null && hashes.get(Number(ref.index)) !== ref.entry_hash) fail('E_RECEIPT_NOT_IN_LOG', `$.receipts[${k}]`);
    }
    if (rec.leaf !== null && rec.kind !== 'VOTE') {
      const lf = rec.leaf, o = opened.get(lf.market_id);
      if (!o || lf.rules_hash !== o.p.rules_hash || Number(rec.head.index) < o.idx) fail('E_RECEIPT_NOT_IN_LOG', `$.receipts[${k}] rules`);
      const c = closed.get(lf.market_id);
      if (c && Number(rec.head.index) >= c.idx) fail('E_RECEIPT_NOT_IN_LOG', `$.receipts[${k}] after close`);
      if (rec.log_entry !== null) {
        const logged = (leavesBy.get(lf.market_id) ?? []).find((x) => x.idx === Number(rec.log_entry.index));
        if (!logged || !same(logged.leaf, lf)) fail('E_RECEIPT_NOT_IN_LOG', `$.receipts[${k}] leaf`);
      }
      if (!myLeaves.has(lf.market_id)) myLeaves.set(lf.market_id, []);
      myLeaves.get(lf.market_id).push(lf);
    }
  });
  for (const [mid, lfs] of myLeaves) {
    if (lfs[0].visibility !== 'NAMES_HIDDEN' || !closed.has(mid)) continue;
    const cp = closed.get(mid).cp;
    for (const lf of lfs) {
      const pr = b.proofs.find((p) => p.tree === 'PREDICTION_SET' && same(p.item, lf));
      if (!pr) fail('E_PROOF_MISSING', `${mid} leaf ${lf.accepted_at}`);
      inclusionCore(pr, cp.root, { tree: 'PREDICTION_SET', community_id: cid, market_id: mid, tree_size: cp.tree_size, visibility: cp.visibility });
    }
  }
  b.proofs.forEach((pr, k) => {
    if (pr.tree === 'VOTES') {
      const root = votesRoots.get(pr.item.dispute_id);
      if (root === undefined || pr.item.voter !== me) fail('E_CONTEXT_MISMATCH', `$.proofs[${k}] vote`);
      inclusionCore(pr, root, { tree: 'VOTES', community_id: cid, market_id: pr.market_id, tree_size: null });
      return;
    }
    if (pr.tree !== 'PAYOUT_LINES') return;
    const s = settled.get(pr.market_id);
    if (!s) fail('E_CONTEXT_MISMATCH', `$.proofs[${k}] unsettled market`);
    const st = s.p.settlement;
    inclusionCore(pr, st.output_root, { tree: 'PAYOUT_LINES', community_id: cid, market_id: pr.market_id, tree_size: st.output_tree_size, visibility: st.visibility });
    if (!(myLeaves.get(pr.market_id) ?? []).some((lf) => lf.participant === pr.item.participant)) fail('E_CONTEXT_MISMATCH', `$.proofs[${k}] not the member's line`);
  });
  let recomputed = 0;
  for (const [mid, { p: sp }] of settled) {
    const st = sp.settlement, cp = sp.checkpoint !== null ? sp.checkpoint : closed.get(mid).cp;
    if (st.visibility === 'OPEN') {
      if (!rulesDocs.has(mid)) fail('E_DOCUMENT_MISSING', mid);
      settlementCore(rulesDocs.get(mid), (leavesBy.get(mid) ?? []).map((x) => x.leaf), cp, sp.resolution, st, sp.lines);
      recomputed += 1;
    } else if (sp.lines.length !== 0 || st.checkpoint_hash !== rhash(cp).toString('hex')) fail('E_SETTLEMENT_MISMATCH', mid);
  }
  return { verified_to: res.verified_to, receipts: String(b.receipts.length), settlements_recomputed: String(recomputed) };
}

// ---------------------------------------------------------------------------------------------------------
// YapChain-facing records: anchors, reserve reports, account receipts (sections 5.11-5.13, 10.7-10.10)
// ---------------------------------------------------------------------------------------------------------
function anchorMemo(period, rootHex) {
  const p = Buffer.alloc(8); p.writeBigUInt64BE(BigInt(period));
  return Buffer.concat([Buffer.from('YB', 'ascii'), Buffer.from([1]), p, Buffer.from(rootHex, 'hex')]);
}
function decodeMemo(hex) {
  const m = Buffer.from(hex, 'hex');
  if (m.length > 128) fail('E_ANCHOR_MEMO', 'longer than max_memo_bytes');
  if (m.length < 3 || m[0] !== 0x59 || m[1] !== 0x42) fail('E_ANCHOR_MEMO', 'prefix');
  if (m[2] !== 1) fail('E_ANCHOR_MEMO', 'version');
  if (m.length !== 43) fail('E_ANCHOR_MEMO', 'length');
  const period = m.readBigUInt64BE(3);
  if (period > 2n ** 63n - 1n) fail('E_ANCHOR_MEMO', 'period');
  return { period: String(period), root: m.subarray(11).toString('hex') };
}
function checkChainTx(tx, path) {
  checkFields(tx, OBJ.chaintx, path);
  if ((tx.type === 'BURN') !== (tx.to === null)) fail('E_BAD_VALUE', `${path} to`);
}
function anchorCore(inp, tl) {
  const { proof, expect: exp, chain_tx: tx, held_head: held } = inp;
  checkRecord(proof, 'yapbet.anchor-proof/1', '$.proof');
  const a = proof.anchor.record;
  tl.verify(proof.anchor, a.signed_at);
  if (a.operator_id !== exp.operator_id || a.chain_id !== exp.chain_id || a.anchor_address !== exp.anchor_address) fail('E_CONTEXT_MISMATCH', 'anchor context');
  if (a.memo !== anchorMemo(a.period, a.root).toString('hex')) fail('E_ANCHOR_MEMO', 'memo');
  if (tx !== null) {
    checkChainTx(tx, '$.chain_tx');
    if (tx.chain_id !== a.chain_id) fail('E_CONTEXT_MISMATCH', 'chain');
    if (tx.tx_id !== proof.tx_id || tx.type !== 'BURN' || tx.sender !== a.anchor_address || tx.amount === '0' || tx.code !== '0' ||
        tx.memo !== a.memo || tx.block_time < a.as_of) fail('E_CHAIN_MISMATCH', 'anchor transaction');
  }
  let anchored = null;
  if (proof.leaf !== null) {
    const lf = proof.leaf;
    const key = th('YAPBET/v1/anchor-key', uuidBytes(exp.community_id ?? '')).toString('hex');
    if (exp.community_id == null || lf.anchor_key !== key) fail('E_CONTEXT_MISMATCH', 'anchor leaf');
    if (!merkleVerify(Number(proof.leaf_index), Number(a.leaf_count), rhash(lf), proof.path.map((x) => Buffer.from(x, 'hex')), Buffer.from(a.root, 'hex')))
      fail('E_MERKLE_PROOF_INVALID', 'anchor leaf');
    anchored = lf.index;
    if (held !== null) {
      checkEnvelope(held, 'yapbet.head/1', '$.held_head');
      tl.verify(held, held.record.signed_at);
      if (held.record.community_id !== exp.community_id) fail('E_CONTEXT_MISMATCH', 'held head');
      if (held.record.index === lf.index && held.record.entry_hash !== lf.entry_hash) fail('E_EQUIVOCATION', `index ${lf.index}`);
    }
  }
  return { period: a.period, root: a.root, on_chain: tx !== null, anchored_index: anchored };
}
function reportCore(env, tl, exp) {
  checkEnvelope(env, 'yapbet.reserve-report/1', '$.report');
  const r = env.record;
  tl.verify(env, r.signed_at);
  if (r.operator_id !== exp.operator_id || r.chain_id !== exp.chain_id) fail('E_CONTEXT_MISMATCH', 'report context');
  return r;
}

const load = (inp, objKey, textKey) => (textKey in inp ? strictParse(inp[textKey]) : inp[objKey]);
const OPS = {
  canonicalize(inp) { const c = canon(load(inp, 'value', 'text')); return { canonical: c.toString('utf8'), sha256: sha(c).toString('hex') }; },
  tagged_hash(inp) { return { hash: th(inp.tag, Buffer.from(inp.msg_hex, 'hex')).toString('hex') }; },
  record_hash(inp) {
    const rec = load(inp, 'record', 'record_text'); checkProfile(rec); checkRecord(rec, inp.schema);
    return { tag: tagFor(inp.schema), canonical: canon(rec).toString('utf8'), hash: rhash(rec).toString('hex') };
  },
  derive_ids(inp) {
    const k = Buffer.from(inp.k_member_hex_TEST_ONLY, 'hex');
    return { cmid: memberId(k, 'yapbet/v1/cmid', inp.community_id, inp.user_id), pmid: memberId(k, 'yapbet/v1/pmid', inp.market_id, inp.user_id),
      account: accountId(k, inp.user_id) };
  },
  key_id(inp) { return { key_id: keyIdOf(inp.public_key) }; },
  signed_bytes(inp) { return { signed_bytes_hex: signedBytes(inp.key_id, Buffer.from(inp.record_hash, 'hex')).toString('hex') }; },
  verify_receipt(inp) {
    const env = load(inp, 'envelope', 'envelope_text'); checkProfile(env); checkProfile(inp.trust);
    return { record_hash: receiptCore(env, buildTimeline(inp.trust), inp.expect) };
  },
  verify_log(inp) {
    const items = load(inp, 'entries', 'entries_text'); checkProfile(items); checkProfile(inp.heads);
    const tl = buildTimeline(inp.trust);
    checkFields(inp.start, { index: 'u', prev_hash: 'h' }, '$.start');
    return logCore(items, inp.heads, inp.start, inp.community_id, tl).res;
  },
  compare_heads(inp) {
    checkProfile(inp); const tl = buildTimeline(inp.trust);
    for (const env of [inp.a, inp.b]) { checkEnvelope(env, 'yapbet.head/1'); tl.verify(env, env.record.signed_at); }
    const ra = inp.a.record, rb = inp.b.record;
    if (ra.community_id !== rb.community_id) fail('E_CONTEXT_MISMATCH');
    if (ra.index === rb.index && ra.entry_hash !== rb.entry_hash) fail('E_EQUIVOCATION', `index ${ra.index}`);
    return { comparable: ra.index === rb.index };
  },
  merkle_root(inp) {
    checkProfile(inp);
    const ds = inp.items.map((it, k) => { checkValue(it, 'item', `$.items[${k}]`); return rhash(it); });
    return { item_hashes: ds.map((d) => d.toString('hex')), root: mth(ds).toString('hex') };
  },
  verify_inclusion(inp) { checkProfile(inp); checkValue(inp.root, 'h', '$.root'); return inclusionCore(inp.proof, inp.root, inp.expect); },
  verify_settlement(inp) { checkProfile(inp); return settlementCore(inp.rules, inp.leaves, inp.checkpoint, inp.resolution, inp.settlement, inp.lines); },
  verify_key_chain(inp) {
    checkProfile(inp); const tl = buildTimeline(inp.trust);
    return { keys: tl.keys.map((k) => ({ key_id: k.key_id, activated_at: k.activated_at, retired_at: k.retired_at, distrust_from: k.distrust_from })) };
  },
  verify_key_set(inp) { checkProfile(inp.envelope); return keysetCore(inp.envelope, buildTimeline(inp.trust)); },
  verify_export(inp) { const b = load(inp, 'bundle', 'bundle_text'); checkProfile(b); return exportCore(b, buildTimeline(inp.trust)); },
  parse_address(inp) {
    checkProfile(inp); checkValue(inp.address, 'addr', '$.address');
    return { account_id: addressToAccountId(inp.address).toString('hex') };
  },
  verify_padded_tree(inp) {
    checkProfile(inp); checkValue(inp.tree, 'e:ptree', '$.tree'); checkValue(inp.pad_salt_hex_TEST_ONLY, 'h', '$.pad_salt');
    checkFields(inp.claimed, { tree_size: 'u', root: 'h' }, '$.claimed');
    const schema = { PREDICTION_SET: 'yapbet.prediction-leaf/1', PAYOUT_LINES: 'yapbet.payout-line/1', BALANCES: 'yapbet.balance-line/1' }[inp.tree];
    const ctx = inp.tree === 'BALANCES' ? ['operator_id', 'period'] : ['community_id', 'market_id'];
    if (!Array.isArray(inp.items)) fail('E_BAD_VALUE', '$.items');
    inp.items.forEach((it, k) => {
      checkRecord(it, schema, `$.items[${k}]`);
      if (ctx.some((f) => it[f] !== inp.items[0][f]) || (inp.tree !== 'BALANCES' && it.visibility !== 'NAMES_HIDDEN')) fail('E_CONTEXT_MISMATCH', `$.items[${k}]`);
    });
    const real = inp.items.map(rhash);
    if (new Set(real.map((h) => h.toString('hex'))).size !== real.length) fail('E_BAD_VALUE', 'duplicate item');
    const size = paddedSize(real.length);
    if (inp.claimed.tree_size !== String(size)) fail('E_PADDING_INVALID', `${real.length} items pad to ${size}`);
    const salt = Buffer.from(inp.pad_salt_hex_TEST_ONLY, 'hex');
    const dummies = [];
    for (let i = 0; i < size - real.length; i++) { const ib = Buffer.alloc(4); ib.writeUInt32BE(i); dummies.push(th('YAPBET/v1/dummy-leaf', Buffer.concat([salt, ib]))); }
    const ds = [...real, ...dummies].sort(Buffer.compare);
    const root = mth(ds).toString('hex');
    if (inp.claimed.root !== root) fail('E_ROOT_MISMATCH');
    return { tree_size: String(size), root, item_hashes: ds.map((d) => d.toString('hex')) };
  },
  encode_anchor_memo(inp) {
    checkProfile(inp); checkValue(inp.period, 'u', '$.period'); checkValue(inp.root, 'h', '$.root');
    const m = anchorMemo(inp.period, inp.root);
    return { memo: m.toString('hex'), length: String(m.length) };
  },
  decode_anchor_memo(inp) {
    checkProfile(inp); checkValue(inp.memo, 'hexb', '$.memo');
    const { period, root } = decodeMemo(inp.memo);
    return { version: '1', period, root };
  },
  verify_anchor(inp) { checkProfile(inp); return anchorCore(inp, buildTimeline(inp.trust)); },
  compare_anchors(inp) {
    checkProfile(inp); const tl = buildTimeline(inp.trust);
    for (const k of ['a', 'b']) { checkEnvelope(inp[k], 'yapbet.anchor/1', `$.${k}`); tl.verify(inp[k], inp[k].record.signed_at); }
    const a = inp.a.record, b = inp.b.record;
    if (a.operator_id !== b.operator_id || a.chain_id !== b.chain_id || a.anchor_address !== b.anchor_address) fail('E_CONTEXT_MISMATCH');
    const samePeriod = a.period === b.period;
    if (samePeriod && (a.root !== b.root || a.leaf_count !== b.leaf_count || a.prev_anchor_hash !== b.prev_anchor_hash)) fail('E_EQUIVOCATION', `period ${a.period}`);
    return { comparable: samePeriod };
  },
  scan_anchors(inp) {
    checkProfile(inp); checkValue(inp.chain_id, 'chain', '$.chain_id'); checkValue(inp.anchor_address, 'addr', '$.anchor_address');
    const byPeriod = new Map();
    inp.txs.forEach((tx, k) => {
      checkChainTx(tx, `$.txs[${k}]`);
      if (tx.chain_id !== inp.chain_id) fail('E_CONTEXT_MISMATCH', `$.txs[${k}]`);
      if (tx.sender !== inp.anchor_address || tx.type !== 'BURN' || tx.code !== '0') return;
      const { period, root } = decodeMemo(tx.memo);
      if (!byPeriod.has(period)) byPeriod.set(period, { period, root, tx_ids: [] });
      const e = byPeriod.get(period);
      if (e.root !== root) fail('E_EQUIVOCATION', `period ${period}`);
      e.tx_ids.push(tx.tx_id);
    });
    const anchored = [...byPeriod.values()].sort((x, y) => (BigInt(x.period) < BigInt(y.period) ? -1 : 1));
    const gaps = [];
    for (let p = BigInt(inp.from_period); p <= BigInt(inp.to_period); p++) if (!byPeriod.has(String(p))) gaps.push(String(p));
    return { anchored, gaps };
  },
  verify_reserve_report(inp) {
    checkProfile(inp.envelope);
    const r = reportCore(inp.envelope, buildTimeline(inp.trust), inp.expect);
    return { reserve_total: r.reserve_total, liabilities_total: r.liabilities_total, operator_equity: r.operator_equity, balances_tree_size: r.balances_tree_size };
  },
  verify_balance_statement(inp) {
    const st = load(inp, 'statement', 'statement_text'); checkProfile(st);
    checkRecord(st, 'yapbet.balance-statement/1', '$.statement');
    const r = reportCore(st.report, buildTimeline(inp.trust), inp.expect);
    const ln = st.line;
    if (ln.operator_id !== r.operator_id || ln.period !== r.period) fail('E_CONTEXT_MISMATCH', 'line of another report');
    if (ln.account !== inp.expect.account) fail('E_CONTEXT_MISMATCH', 'line of another member');
    if (st.tree_size !== r.balances_tree_size) fail('E_PADDING_INVALID', 'tree_size');
    const ih = rhash(ln);
    if (!merkleVerify(Number(st.leaf_index), Number(st.tree_size), ih, st.path.map((x) => Buffer.from(x, 'hex')), Buffer.from(r.balances_root, 'hex')))
      fail('E_MERKLE_PROOF_INVALID', 'balance line');
    return { total: ln.total, item_hash: ih.toString('hex') };
  },
  verify_account_receipt(inp) {
    const env = load(inp, 'envelope', 'envelope_text'); checkProfile(env); checkProfile(inp.chain_tx);
    const kinds = ['yapbet.deposit-receipt/1', 'yapbet.grant-receipt/1', 'yapbet.withdrawal-receipt/1'];
    if (!kinds.includes(inp.schema)) fail('E_SCHEMA_MISMATCH', inp.schema);
    checkEnvelope(env, inp.schema);
    const rec = env.record, exp = inp.expect, tx = inp.chain_tx;
    buildTimeline(inp.trust).verify(env, rec.issued_at);
    if (rec.operator_id !== exp.operator_id || rec.chain_id !== exp.chain_id || rec.account !== exp.account) fail('E_CONTEXT_MISMATCH', 'account context');
    if (tx !== null) {
      checkChainTx(tx, '$.chain_tx');
      if (tx.chain_id !== rec.chain_id) fail('E_CONTEXT_MISMATCH', 'chain');
      let want;
      if (rec.schema === 'yapbet.deposit-receipt/1') want = { sender: rec.sender, to: rec.reserve_address, amount: rec.amount };
      else if (rec.schema === 'yapbet.withdrawal-receipt/1' && rec.stage === 'FINAL') want = { sender: rec.from_address, to: rec.to_address, amount: rec.net, fee: rec.fee };
      else fail('E_CHAIN_MISMATCH', 'no transaction for this receipt');
      if (rec.schema === 'yapbet.withdrawal-receipt/1' && tx.memo !== '') fail('E_CHAIN_MISMATCH', 'memo must be empty');
      Object.assign(want, { tx_id: rec.tx_id, height: rec.height, block_time: rec.block_time, type: 'TRANSFER', code: '0' });
      if (Object.entries(want).some(([k, v]) => tx[k] !== v)) fail('E_CHAIN_MISMATCH', 'transaction');
    }
    return { record_hash: rhash(rec).toString('hex') };
  },
  verify_addresses(inp) {
    checkProfile(inp);
    const tl = buildTimeline(inp.trust), { envelope: env, previous: prev, expect: exp } = inp;
    checkEnvelope(env, 'yapbet.addresses/1', '$.envelope');
    const r = env.record;
    tl.verify(env, r.valid_from);
    const ctx = ['operator_id', 'chain_id', 'genesis_hash'];
    if (ctx.some((k) => r[k] !== exp[k])) fail('E_CONTEXT_MISMATCH', 'publication context');
    if (prev === null) { if (r.prev_publication_hash !== null) fail('E_CHAIN_LINK', 'previous missing'); }
    else {
      checkEnvelope(prev, 'yapbet.addresses/1', '$.previous');
      tl.verify(prev, prev.record.valid_from);
      if (ctx.some((k) => prev.record[k] !== r[k])) fail('E_CONTEXT_MISMATCH', 'previous of another deployment');
      if (r.prev_publication_hash !== rhash(prev.record).toString('hex') || r.valid_from <= prev.record.valid_from) fail('E_CHAIN_LINK', 'chain');
    }
    const of = (role) => r.addresses.filter((a) => a.role === role).map((a) => a.address);
    return { anchor_address: of('ANCHOR')[0], hot: of('HOT'), cold: of('COLD'), record_hash: rhash(r).toString('hex') };
  },
  verify_settlement_commitment(inp) {
    // canonical formats 5.6a / 5.8a: H(tag, first || second), each input exactly 32 raw bytes, fixed order
    const tags = { MARKET: 'YAPBET/v1/settlement-input', CHALLENGE: 'YAPBET/v1/challenge-settlement-input' };
    if (!Object.hasOwn(tags, inp.kind)) fail('E_BAD_VALUE', '$.kind');
    const hex32 = (v, path) => { if (typeof v !== 'string' || !/^[0-9a-f]{64}$/.test(v)) fail('E_BAD_VALUE', path); return Buffer.from(v, 'hex'); };
    const a = hex32(inp.first_hash, '$.first_hash'), b = hex32(inp.second_hash, '$.second_hash'), claimed = hex32(inp.commitment, '$.commitment');
    const src = inp.sources;
    if (src !== undefined && src !== null) {
      if (inp.kind === 'MARKET') {
        checkRecord(src.checkpoint, 'yapbet.prediction-set/1', '$.sources.checkpoint');
        checkRecord(src.resolution, 'yapbet.resolution/1', '$.sources.resolution');
        if (!rhash(src.checkpoint).equals(a) || !rhash(src.resolution).equals(b)) fail('E_HASH_MISMATCH', 'sources');
        if (src.resolution.checkpoint_hash !== inp.first_hash) fail('E_HASH_MISMATCH', 'C4 names another C3');
        if (src.resolution.market_id !== src.checkpoint.market_id) fail('E_CONTEXT_MISMATCH', 'C3/C4 market');
      } else {
        checkRecord(src.terms, 'yapbet.challenge-terms/1', '$.sources.terms');
        checkLogItem(src.outcome_entry, '$.sources.outcome_entry');
        const { entry: e, payload: p } = src.outcome_entry;
        if (e.type !== 'CHALLENGE_OUTCOME_PROPOSED' || p === null) fail('E_CONTEXT_MISMATCH', 'deciding entry type');
        if (payloadHash(p).toString('hex') !== e.payload_hash) fail('E_HASH_MISMATCH', 'outcome payload');
        if (p.challenge_id !== src.terms.challenge_id || e.community_id !== src.terms.community_id) fail('E_CONTEXT_MISMATCH', 'challenge');
        if (!rhash(src.terms).equals(a) || !rhash(e).equals(b)) fail('E_HASH_MISMATCH', 'sources');
      }
    }
    const got = th(tags[inp.kind], Buffer.concat([a, b]));
    if (!got.equals(claimed)) fail('E_HASH_MISMATCH', `${inp.kind} input_commitment`);
    return { commitment: got.toString('hex') };
  },
};
const NEEDS_TRUST = new Set(['verify_receipt', 'verify_log', 'compare_heads', 'verify_key_chain', 'verify_key_set', 'verify_export',
  'verify_anchor', 'compare_anchors', 'verify_addresses', 'verify_reserve_report', 'verify_balance_statement', 'verify_account_receipt']);

// ---------------------------------------------------------------------------------------------------------
const dir = process.argv[2] ?? join(dirname(fileURLToPath(import.meta.url)), '..', 'vectors', 'crypto');
let pos = 0, neg = 0; const errors = [];
for (const name of readdirSync(dir).filter((f) => f.endsWith('.json')).sort()) {
  const file = JSON.parse(readFileSync(join(dir, name), 'utf8'));
  for (const c of file.cases) {
    const inp = structuredClone(c.input);
    if (!('trust' in inp) && NEEDS_TRUST.has(c.op) && file.context.trust) inp.trust = file.context.trust;
    let out = {}, got = 'OK';
    try { out = OPS[c.op](inp); } catch (e) { if (!(e instanceof VErr)) throw e; got = e.code; }
    if (got !== c.expected.result) { errors.push(`${name} ${c.id}: expected ${c.expected.result}, got ${got}`); continue; }
    const bad = Object.entries(c.expected).filter(([k, v]) => k !== 'result' && !(k in out && same(out[k], v)));
    if (bad.length) { errors.push(`${name} ${c.id}: output ${bad[0][0]} differs`); continue; }
    if (got === 'OK') pos++; else neg++;
  }
}
for (const e of errors) console.log('FAIL', e);
console.log(`node independent verifier (${process.version}): ${pos} positive OK, ${neg} negative rejected with the expected code, ${errors.length} failures`);
process.exit(errors.length ? 1 : 0);
