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

// ---------------------------------------------------------------------------------------------------------
// Record definitions (kept independently of the Python generator; both follow canonical-formats.md)
// ---------------------------------------------------------------------------------------------------------
const ZERO32 = '0'.repeat(64);
const OPERATOR_ID = 'yapbet-test';
const ATOM = {
  u: /^(0|[1-9][0-9]{0,18})$/, p: /^[1-9][0-9]?$/, id: /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/,
  t: /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z$/, h: /^[0-9a-f]{64}$/, sig: /^[0-9a-f]{128}$/,
  m: /^[a-z2-7]{26}$/, op: /^[a-z0-9][a-z0-9-]{0,31}$/, lang: /^[a-z]{2}$/, code: /^[A-Z][A-Z0-9_]{0,39}$/,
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
  modtarget: E('MARKET,CHALLENGE,COMMENT,EVIDENCE,MEMBER'), modaction: E('HIDE,REMOVE,RESTORE,APPROVE,REJECT'),
  notice: E('RESTORE_FROM_BACKUP,KEY_COMPROMISE,SETTLEMENT_FROZEN,SETTLEMENT_UNFROZEN'),
};
const OBJ = {
  pos: { index: 'u', entry_hash: 'h' },
  vote: { voter: 'm', vote: 'e:vote' },
  tally: { yes: 'u', no: 'u', invalid: 'u' },
  keyrec: { key_id: 'h', algorithm: 'e:alg', public_key: 'h', purpose: 'e:purpose', status: 'e:kstatus', activated_at: 't',
    retired_at: 't?', compromised_since: 't?', introduced_by: 'h?' },
};
const RECORDS = {
  'yapbet.policy/1': { community_id: 'id', policy_version: 'u', allowance: 'u', min_stake: 'u', stake_cap: 'u', dispute_window_seconds: 'u',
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
    root: 'h', leaf_count: 'u?', total_yes: 'u?', total_no: 'u?', totals_commitment: 'h?' },
  'yapbet.set-totals/1': { community_id: 'id', market_id: 'id', leaf_count: 'u', total_yes: 'u', total_no: 'u', salt: 'h' },
  'yapbet.resolution/1': { community_id: 'id', market_id: 'id', checkpoint_hash: 'h', outcome: 'e:outcome', event_time: 't?',
    basis: 'e:basis', void_cause: 'e:void?', proposal_entry: 'o:pos?', decision_entry: 'o:pos?', evidence_hashes: 'L:h', finalized_at: 't' },
  'yapbet.settlement/1': { community_id: 'id', market_id: 'id', visibility: 'e:visibility', checkpoint_hash: 'h', resolution_hash: 'h',
    outcome: 'e:outcome', event_time: 't?', kind: 'e:skind', reason: 'e:sreason', void_cause: 'e:void?', scored: 'b', rake_bps: 'u',
    residual_policy: 'e:residual', total: 'u?', eligible_total: 'u?', late_refund_total: 'u?', winning_pool: 'u?', losing_pool: 'u?',
    residual: 'u?', line_count: 'u?', totals_commitment: 'h?', output_root: 'h', settled_at: 't' },
  'yapbet.settlement-totals/1': { community_id: 'id', market_id: 'id', total: 'u', eligible_total: 'u', late_refund_total: 'u',
    winning_pool: 'u?', losing_pool: 'u?', residual: 'u', line_count: 'u', salt: 'h' },
  'yapbet.payout-line/1': { community_id: 'id', market_id: 'id', participant: 'm', side: 'e:side', stake_total: 'u',
    eligible_stake: 'u', late_refund: 'u', payout: 'u', residual_share: 'u', amount: 'u', first_seq: 'u', salt: 'h' },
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
};
const LEAF = 'r:yapbet.prediction-leaf/1';
const PAYLOADS = {
  COMMUNITY_CREATED: { owner: 'm', operator_id: 'op', key_id: 'h', policy: 'r:yapbet.policy/1' },
  POLICY_CHANGED: { changed_by: 'm', policy: 'r:yapbet.policy/1' },
  INVITATION_CREATED: { invitation_id: 'id', created_by: 'm', expires_at: 't', max_uses: 'u' },
  INVITATION_REVOKED: { invitation_id: 'id', revoked_by: 'm' },
  MEMBER_JOINED: { member: 'm', role: 'e:role', allowance: 'u', invitation_id: 'id?' },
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
  POINTS_CORRECTED: { correction_id: 'id', member: 'm', amount: 'u', reason_hash: 'h', ref: 'o:pos?' },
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
    if (t === 'u' && BigInt(v) > 2n ** 63n - 1n) fail('E_BAD_VALUE', path);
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
  }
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
      item.community_id !== proof.community_id || item.market_id !== proof.market_id) fail('E_CONTEXT_MISMATCH', 'proof context');
  const idx = Number(proof.leaf_index), size = Number(proof.tree_size);
  if (proof.tree === 'PREDICTION_SET' && item.seq !== null && idx !== Number(item.seq) - 1) fail('E_MERKLE_PROOF_INVALID', 'leaf_index != seq - 1');
  if (expect.tree_size != null && size !== Number(expect.tree_size)) fail('E_MERKLE_PROOF_INVALID', 'tree_size');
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
  want.forEach((w, k) => { for (const f of Object.keys(w)) if (lines[k][f] !== w[f]) fail('E_SETTLEMENT_MISMATCH', `line ${w.participant}`); });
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
      inclusionCore(pr, cp.root, { tree: 'PREDICTION_SET', community_id: cid, market_id: mid, tree_size: null });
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
    inclusionCore(pr, st.output_root, { tree: 'PAYOUT_LINES', community_id: cid, market_id: pr.market_id, tree_size: null });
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
    return { cmid: memberId(k, 'yapbet/v1/cmid', inp.community_id, inp.user_id), pmid: memberId(k, 'yapbet/v1/pmid', inp.market_id, inp.user_id) };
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
};
const NEEDS_TRUST = new Set(['verify_receipt', 'verify_log', 'compare_heads', 'verify_key_chain', 'verify_key_set', 'verify_export']);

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
