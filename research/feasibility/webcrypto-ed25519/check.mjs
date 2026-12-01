// Feasibility check: does standard Web Crypto Ed25519 reproduce YapChain v2 tx signatures, account ids and tx ids?
import { readFileSync } from 'node:fs';
const { subtle } = globalThis.crypto;
const hex = h => Uint8Array.from(h.match(/../g) ?? [], b => parseInt(b, 16));
const toHex = b => Buffer.from(b).toString('hex');
const cat = (...a) => { const o = new Uint8Array(a.reduce((n, x) => n + x.length, 0)); let i = 0; for (const x of a) { o.set(x, i); i += x.length; } return o; };
const enc = s => new TextEncoder().encode(s);
const htag = async (tag, msg) => new Uint8Array(await subtle.digest('SHA-256', cat(Uint8Array.of(tag.length), enc(tag), msg)));
const PKCS8 = hex('302e020100300506032b657004220420');
const v = JSON.parse(readFileSync(process.argv[2], 'utf8')).vectors.encode;
let ok = 0;
for (const t of v) {
  const key = await subtle.importKey('pkcs8', cat(PKCS8, hex(t.seed)), { name: 'Ed25519' }, true, ['sign']);
  const jwk = await subtle.exportKey('jwk', key);
  const pub = Buffer.from(jwk.x, 'base64url');
  const msg = cat(enc('YAPCHAIN/TX/V2\0'), hex(t.body_hex));
  const sig = new Uint8Array(await subtle.sign({ name: 'Ed25519' }, key, msg));
  const acct = await htag('YAP/addr/v1', cat(Uint8Array.of(0), pub));
  const txid = await htag('YAP/txid/v1', hex(t.tx_hex));
  const sigOk = toHex(sig) === t.signature, acctOk = toHex(acct) === t.sender_account_id;
  const txOk = t.tx_id ? toHex(txid) === t.tx_id : 'n/a';
  const tail = t.tx_hex.endsWith(t.signature);
  // non-extractable variant: import again with extractable=false and sign
  const k2 = await subtle.importKey('pkcs8', cat(PKCS8, hex(t.seed)), { name: 'Ed25519' }, false, ['sign']);
  const sig2 = toHex(new Uint8Array(await subtle.sign({ name: 'Ed25519' }, k2, msg)));
  console.log(`${t.name}: signature=${sigOk} account_id=${acctOk} tx_id=${txOk} sig_is_tx_tail=${tail} nonextractable_same_sig=${sig2 === t.signature}`);
  if (sigOk && acctOk && txOk !== false && sig2 === t.signature) ok++;
}
console.log(`${ok}/${v.length} vectors reproduced with Web Crypto Ed25519 (node ${process.version})`);
