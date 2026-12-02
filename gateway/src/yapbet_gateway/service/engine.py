"""The gateway service loop (state machines §11.3, §11.5; M1.2 contract §6.2, §7).

One process, one database connection (role ``yapbet_gateway``), one append-only journal. Every database step is a
short ``READ COMMITTED`` transaction; no lock is held across a node call — except the offline signing itself, which
G2 performs under the obligation lock by design (the signer reaches no network). Order of a :meth:`tick`:

1. :meth:`confirm_open` — classify every open intent from the own node (``executed``, proof F3, foreign → HALTED);
2. :meth:`cancel_released` — ``NOT_EXECUTED`` intents of ``CANCELLED`` obligations → ``CANCELLED`` (frees the nonce
   for re-binding);
3. :meth:`resign_proven` — ``NOT_EXECUTED`` intents of live obligations: same nonce, fresh window;
4. :meth:`sign_ready` — new obligations: G1–G3, then G4;
5. :meth:`broadcast_pending` — G5 for every attempt that may still execute.

:meth:`startup` runs before the first tick: network identity, temp-file cleanup (a crash inside G1–G3 leaves only a
temporary file), journal ⇄ database (re-journal committed attempts; journal entries newer than the database are
re-imported or the service refuses to start), then a confirmation round before anything new is signed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid7

import psycopg

from yapbet_gateway.adapter import ChainAdapter
from yapbet_gateway.bech32m import encode_address
from yapbet_gateway.db import Connection, transaction
from yapbet_gateway.decoder import BurnPayload, DecodedTx, TransferPayload
from yapbet_gateway.errors import (
    ChainUnavailable,
    FeeRejected,
    JournalError,
    NetworkMismatch,
    ObligationRejected,
    ParamsMismatch,
    SenderHalted,
    SignedTxMismatch,
    SigningFailed,
)
from yapbet_gateway.fees import FeePolicy
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.journal import Journal
from yapbet_gateway.lifecycle import ExpectedNetwork
from yapbet_gateway.model import ChainParams, NetworkIdentity, SubmitKind, SubmitOutcome
from yapbet_gateway.schema import ChainOp, IntentStatus, ObligationCancelState
from yapbet_gateway.service import failpoints as fp
from yapbet_gateway.service import store
from yapbet_gateway.service.records import attempt_record, journaled_attempts, journaled_halts
from yapbet_gateway.service.store import OPEN_STATUSES, DecodedFields, IntentRow, ObligationRow
from yapbet_gateway.signing import Broadcaster, Signer, SignRequest
from yapbet_gateway.verifier import IntendedTx, verify_signed_tx

logger = logging.getLogger("yapbet_gateway.service")


class JournalAhead(JournalError):
    """The journal holds attempts the database does not (a restored backup): nothing may be allocated or signed
    until they are re-imported as potentially executable (accounting §9.6)."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__(f"{len(missing)} journaled attempt(s) missing from the database: {', '.join(missing[:5])}")
        self.missing = missing


class NonceHeldByJournal(JournalError):
    """Allocation would reuse a nonce that an unresolved journaled attempt holds."""


class ImportRejected(ObligationRejected):
    """Pre-signed bytes do not fit their obligation (fields, fee, nonce or window): nothing was imported."""


Reimporter = Callable[[Journal], int]


@dataclass(slots=True)
class TickReport:
    confirmed: dict[str, str] = field(default_factory=dict)
    signed: list[str] = field(default_factory=list)
    resigned: list[str] = field(default_factory=list)
    broadcasts: dict[str, str] = field(default_factory=dict)
    cancelled_intents: int = 0
    skipped: dict[str, str] = field(default_factory=dict)
    own_node: str = "ok"  # "unavailable": the own node did not answer, the tick took no decision (not ready)


@dataclass(frozen=True, slots=True)
class Preflight:
    ident: NetworkIdentity
    fee: int
    expires_at_ms: int


class GatewayService:
    def __init__(
        self,
        *,
        conn: Connection,
        adapter: ChainAdapter,
        signer: Signer,
        broadcaster: Broadcaster,
        journal: Journal,
        pin_params: ChainParams,
        expected: ExpectedNetwork,
        fee_policy: FeePolicy,
        hrp: str,
        workdir: Path,
        hot_key_name: str | None,
        extra_keys: Mapping[str, str] | None = None,
        ttl_ms: int = 600_000,
        rebroadcast_s: float = 30.0,
        worker_id: str = "yapbet-gateway",
        reimporter: Reimporter | None = None,
    ) -> None:
        if not signer.offline:
            raise ValueError("the gateway signs offline only")
        if ttl_ms > pin_params.max_tx_ttl_ms:
            raise ValueError("ttl above max_tx_ttl_ms")
        self.conn = conn
        self.adapter = adapter
        self.signer = signer
        self.broadcaster = broadcaster
        self.journal = journal
        self.pin_params = pin_params
        self.expected = expected
        self.fee_policy = fee_policy
        self.hrp = hrp
        self.workdir = workdir
        self.hot_key_name = hot_key_name
        self.keys: dict[str, str] = dict(extra_keys or {})
        self.ttl_ms = ttl_ms
        self.rebroadcast_s = rebroadcast_s
        self.worker_id = worker_id
        self.reimporter = reimporter
        self.halted: dict[str, str] = {}
        self.alerts: list[tuple[str, dict[str, Any]]] = []
        self.last_sent: dict[str, float] = {}
        self.started = False

    # ------------------------------------------------------------------ helpers

    def _alert(self, event: str, **fields: Any) -> None:
        self.alerts.append((event, fields))
        logger.error("ALERT %s %s", event, fields)

    def check_network(self) -> NetworkIdentity:
        """Chain id + genesis hash vs configuration; parameters vs the pin (F9) — before every signing."""
        ident = self.adapter.network_identity()
        if ident.chain_id != self.expected.chain_id or ident.genesis_hash != self.expected.genesis_hash:
            raise NetworkMismatch(f"node reports {ident.chain_id}/{ident.genesis_hash}; configured {self.expected}")
        if self.adapter.params() != self.pin_params:
            raise ParamsMismatch("node parameters differ from the pin")
        return ident

    def _read[T](self, fn: Callable[[Connection], T]) -> T:
        with transaction(self.conn) as c:
            return fn(c)

    def _halt_sender(self, sender: str, reason: str) -> None:
        if sender not in self.halted:
            self.halted[sender] = reason
            self.journal.append("halt", {"sender": sender, "reason": reason})
            self._alert("sender_halted", sender=sender, reason=reason)

    def _decoded_fields(self, tx: DecodedTx) -> DecodedFields:
        p = tx.payload
        if isinstance(p, TransferPayload):
            op, recipient, amount = ChainOp.TRANSFER, encode_address(self.hrp, p.to_account_id), p.amount
        elif isinstance(p, BurnPayload):
            op, recipient, amount = ChainOp.BURN, None, p.amount
        else:  # pragma: no cover - the verifier refuses other payloads
            raise SignedTxMismatch(["payload"])
        return DecodedFields(
            chain_id=tx.chain_id, sender=tx.sender_address(self.hrp), nonce=tx.nonce, fee=tx.fee,
            expires_at_ms=tx.expires_at_ms, op=op, recipient=recipient, amount=amount, memo=tx.memo,
        )  # fmt: skip

    def _journal_attempt(self, attempt_id: UUID) -> None:
        """G4: append the committed attempt with its context and ``fsync`` (unconditionally: also when the obligation
        was cancelled meanwhile — bytes that exist are potentially executable)."""

        def load(c: Connection) -> dict[str, Any]:
            a = store.attempt(c, attempt_id)
            if a is None:
                raise RuntimeError("a: row vanished")
            it = store.intent(c, a.intent_id)
            if it is None:
                raise RuntimeError("it: row vanished")
            ob = store.obligation(c, it.obligation_id)
            if ob is None:
                raise RuntimeError("ob: row vanished")
            w = store.withdrawal_record(c, ob.withdrawal_id) if ob.withdrawal_id else None
            return attempt_record(a, it, ob, w)

        rec = self._read(load)
        if self.journal.attempt_bytes(rec["yap_tx_id"]) is None:
            self.journal.append("attempt", rec)

    def _clean_workdir(self) -> None:
        """A crash inside G1–G3 leaves at most a temporary signed file: nothing in the database, never journaled or
        sent. It is destroyed before anything else happens (T-CRASH-12)."""
        self.workdir.mkdir(parents=True, exist_ok=True)
        for f in self.workdir.iterdir():
            if f.is_file():
                f.unlink()
                logger.warning("deleted leftover signing file %s (crash inside G1-G3)", f.name)

    # ------------------------------------------------------------------ halt clearance (operator)

    def load_keys(self) -> None:
        """The wallet key of every active hot address (as at start-up, without touching the journal)."""
        if self.hot_key_name:
            for hot in self._read(store.hot_addresses):
                self.keys.setdefault(hot, self.hot_key_name)

    def verification_probe(self, sender: str) -> list[str]:
        """Sign a throwaway transfer of ``sender`` OFFLINE and verify the file's bytes (R-3, R-5): returns the fields
        in which signer and verifier disagree (empty: they agree). The probe expires before the node's latest block
        (consensus time), so it can never execute; it is deleted at once and never stored, journaled or sent."""
        if sender not in self.keys:
            raise ObligationRejected(f"no wallet key for {sender}")
        ident = self.check_network()
        nonce = self.adapter.account(sender).nonce
        req = SignRequest(key_name=self.keys[sender], sender=sender, recipient=sender, amount=1,
                          fee=self.fee_policy.select(False), nonce=nonce, expires_at_ms=ident.last_block_time_ms - 1,
                          memo=b"", chain_id=self.expected.chain_id)  # fmt: skip
        art = self.signer.sign_transfer(req, self.workdir)
        try:
            intended = IntendedTx(chain_id=req.chain_id, sender=sender, nonce=nonce, fee=req.fee,
                                  expires_at_ms=req.expires_at_ms, payload_type="transfer", amount=1,
                                  recipient=sender, memo=b"")  # fmt: skip
            verify_signed_tx(art.tx_bytes, intended, hrp=self.hrp, params=self.pin_params)
            return []
        except SignedTxMismatch as e:
            return list(e.fields)
        finally:
            art.path.unlink(missing_ok=True)

    def clear_halt(self, sender: str, *, operator: str, reason: str) -> dict[str, Any]:
        """The operator command behind ``yapbet-gateway clear-halt`` (runbook "Gateway HALT"). Clears a sender halt
        recorded in the journal (a verification mismatch, G2) only after its cause is resolved, shown by a passing
        :meth:`verification_probe`; appends an ``unhalt`` journal line (hash-chained, fsynced: the audit record) with
        the operator, the reason and the cleared halt. A ``HALTED`` intent (a foreign transaction executed on our
        nonce, F4/F6) is never cleared here: that is a reserve incident for reconciliation and an owner decision."""
        if not operator.strip() or len(reason.strip()) < 20:
            raise ObligationRejected("an operator name and a reason of at least 20 characters are required")
        halts = journaled_halts(self.journal)
        if sender not in halts:
            raise ObligationRejected(f"{sender} is not halted by the journal")
        db_halted = self._read(store.halted_senders)
        if sender in db_halted:
            raise ObligationRejected(
                f"{sender} has a HALTED intent ({db_halted[sender]}): an owner decision, not clearable here"
            )
        self.load_keys()
        bad = self.verification_probe(sender)
        if bad:
            raise SignedTxMismatch(bad)
        entry = {"sender": sender, "operator": operator.strip(), "reason": reason.strip(), "cleared": halts[sender],
                 "probe": "signer and verifier agree", "at_ms": int(time.time() * 1000)}  # fmt: skip
        self.journal.append("unhalt", entry)
        self.halted.pop(sender, None)
        logger.warning("AUDIT gateway halt of %s cleared by %s: %s", sender, operator, reason)
        return entry

    # ------------------------------------------------------------------ start-up

    def startup(self) -> None:
        self.check_network()
        self._clean_workdir()
        self.halted.update(journaled_halts(self.journal))
        self.halted.update(self._read(store.halted_senders))
        if self.hot_key_name:
            for hot in self._read(store.hot_addresses):
                self.keys.setdefault(hot, self.hot_key_name)
        self.sync_journal()
        self.confirm_open()  # confirm by identifiers before anything new is signed
        with transaction(self.conn) as c:
            store.heartbeat(c, self.worker_id)
        self.started = True

    def sync_journal(self) -> None:
        """Database ⊆ journal (append what a crash after G3 left unjournaled) and journal ⊆ database (re-import
        what a restore lost, or refuse)."""
        db_attempts = self._read(store.all_attempts)
        journaled = {j.yap_tx_id for j in journaled_attempts(self.journal)}
        for a in db_attempts:
            if a.yap_tx_id_hex not in journaled:
                logger.warning("attempt %s was committed but not journaled (crash after G3): journaling it now",
                               a.yap_tx_id_hex)  # fmt: skip
                self._journal_attempt(a.id)
        in_db = {a.yap_tx_id_hex for a in db_attempts}
        missing = [j.yap_tx_id for j in journaled_attempts(self.journal) if j.yap_tx_id not in in_db]
        if missing:
            if self.reimporter is None:
                raise JournalAhead(missing)
            n = self.reimporter(self.journal)
            logger.warning("re-imported %d journaled attempt(s) as potentially executable", n)
            in_db = {a.yap_tx_id_hex for a in self._read(store.all_attempts)}
            still = [j.yap_tx_id for j in journaled_attempts(self.journal) if j.yap_tx_id not in in_db]
            if still:
                raise JournalAhead(still)

    def _assert_nonce_free(self, c: Connection, sender: str, nonce: int) -> None:
        """Never allocate a nonce that an unresolved journaled attempt holds (it may still execute)."""
        for j in journaled_attempts(self.journal):
            if j.sender != sender or j.nonce != nonce:
                continue
            row = c.execute(
                """SELECT i.status FROM chain_intent_attempt a JOIN chain_intent i ON i.id = a.intent_id
                   WHERE a.yap_tx_id = %s""",
                (bytes.fromhex(j.yap_tx_id),),
            ).fetchone()
            if row is None or IntentStatus(row[0]) is not IntentStatus.CANCELLED:
                raise NonceHeldByJournal(f"nonce {nonce} of {sender} is held by journaled attempt {j.yap_tx_id}")

    # ------------------------------------------------------------------ one round

    def tick(self) -> TickReport:
        if not self.started:
            self.startup()
        rep = TickReport()
        try:
            rep.confirmed = self.confirm_open()
            rep.cancelled_intents = self.cancel_released()
            rep.resigned = self.resign_proven(rep)
            rep.signed = self.sign_ready(rep)
            rep.broadcasts = self.broadcast_pending()
        except ChainUnavailable as e:
            rep.own_node = "unavailable"
            logger.warning("own node unavailable: %s (no decision taken)", e)
        if "own node unavailable" in rep.confirmed.values():
            rep.own_node = "unavailable"
        with transaction(self.conn) as c:
            store.heartbeat(c, self.worker_id)
        return rep

    # ------------------------------------------------------------------ G1-G4

    def _preflight(self, ob: ObligationRow) -> Preflight:
        """Node reads before the transaction (no lock across a node call): identity, recipient existence → fee."""
        if ob.sender in self.halted:
            raise SenderHalted(f"{ob.sender}: {self.halted[ob.sender]}")
        ident = self.check_network()
        creates = (
            ob.op is ChainOp.TRANSFER and ob.recipient is not None and not self.adapter.account(ob.recipient).exists
        )
        fee = self.fee_policy.select(creates)
        if fee > ob.max_fee:
            raise FeeRejected(f"fee {fee} above the obligation's max_fee {ob.max_fee} (FEE_INCREASED)")
        # consensus time of the own node's latest block + ttl; the config refuses a ttl below one idle heartbeat of
        # block-time lag (service/config.py MIN_TTL_MS), so the window is still open at the next block's time
        return Preflight(ident, fee, ident.last_block_time_ms + self.ttl_ms)

    def _sign_and_verify(self, ob: ObligationRow, nonce: int, pf: Preflight) -> tuple[bytes, DecodedFields, Path]:
        """G2: offline signing with every field explicit, then the FILE's bytes decoded and compared (R-3, R-5)."""
        if ob.op is not ChainOp.TRANSFER or ob.recipient is None:
            raise ObligationRejected("the CLI bridge signs transfers only (anchors come later)")
        req = SignRequest(key_name=self.keys[ob.sender], sender=ob.sender, recipient=ob.recipient, amount=ob.amount,
                          fee=pf.fee, nonce=nonce, expires_at_ms=pf.expires_at_ms, memo=ob.memo,
                          chain_id=self.expected.chain_id)  # fmt: skip
        art = self.signer.sign_transfer(req, self.workdir)
        fp.hit("gateway.after_signing")
        intended = IntendedTx(chain_id=req.chain_id, sender=req.sender, nonce=nonce, fee=req.fee,
                              expires_at_ms=req.expires_at_ms, payload_type="transfer", amount=req.amount,
                              recipient=req.recipient, memo=req.memo)  # fmt: skip
        try:
            tx = verify_signed_tx(art.tx_bytes, intended, hrp=self.hrp, params=self.pin_params)
        except SignedTxMismatch as e:
            art.path.unlink(missing_ok=True)  # destroyed: never in the database, the journal or a node
            self._halt_sender(ob.sender, f"verification mismatch: {', '.join(e.fields)}")
            raise
        return art.tx_bytes, self._decoded_fields(tx), art.path

    def sign_new(self, obligation_id: UUID) -> str:
        ob = self._read(lambda c: store.obligation(c, obligation_id))
        if ob is None:
            return "missing"
        pf = self._preflight(ob)
        path: Path | None = None
        try:
            with transaction(self.conn) as c:
                locked = store.lock_obligation(c, obligation_id)  # G1: the lock of record
                if locked is None:
                    raise RuntimeError("locked: row vanished")
                if locked.cancel_state is not ObligationCancelState.NONE:
                    return f"cancel_state {locked.cancel_state}: no nonce"
                if store.withdrawals_frozen(c) and not locked.protective:
                    return "frozen"
                if store.intent_of(c, obligation_id) is not None:
                    return "has intent"
                fp.hit("gateway.after_obligation_lock")
                nonce, rebound = store.allocate_nonce(c, locked.sender)
                self._assert_nonce_free(c, locked.sender, nonce)
                intent_id = uuid7()
                store.bind_intent(c, intent_id, obligation_id, locked.sender, nonce, rebound)
                fp.hit("gateway.after_nonce_allocation")
                tx_bytes, decoded, path = self._sign_and_verify(locked, nonce, pf)
                ids = TxIdentifiers.of(tx_bytes)
                attempt_id = uuid7()
                store.insert_attempt(c, attempt_id, intent_id, 1, tx_bytes, bytes.fromhex(ids.yap_tx_id),
                                     bytes.fromhex(ids.cometbft_tx_hash), decoded)  # fmt: skip
                if not store.cas_status(c, intent_id, IntentStatus.PLANNED, IntentStatus.SIGNED):
                    raise RuntimeError("intent left PLANNED inside its own transaction")
                fp.hit("gateway.before_commit")
        finally:
            if path is not None:
                path.unlink(missing_ok=True)  # committed: the database (then the journal) holds the bytes
        fp.hit("gateway.after_commit")
        self._journal_attempt(attempt_id)  # G4
        fp.hit("gateway.after_journal")
        logger.info("signed obligation %s nonce %d%s: %s", ob.key, nonce, " (re-bound)" if rebound else "",
                    ids.yap_tx_id)  # fmt: skip
        return ids.yap_tx_id

    def sign_ready(self, rep: TickReport | None = None) -> list[str]:
        out: list[str] = []
        for ob in self._read(lambda c: store.ready_obligations(c, set(self.keys))):
            try:
                r = self.sign_new(ob.id)
            except SenderHalted as e:
                r = f"halted: {e}"
            except (FeeRejected, SignedTxMismatch, SigningFailed, ObligationRejected, NonceHeldByJournal) as e:
                self._alert("signing_refused", obligation=ob.key, error=f"{type(e).__name__}: {e}")
                r = f"refused: {e}"
            except psycopg.errors.CheckViolation as e:  # the database refused (cancelled or frozen meanwhile)
                r = f"database refused: {e.diag.message_primary}"
            if len(r) == 64:
                out.append(r)
            elif rep is not None:
                rep.skipped[ob.key] = r
        return out

    # ------------------------------------------------------------------ re-signing after a proof (same nonce)

    def resign(self, intent: IntentRow) -> str:
        ob = self._read(lambda c: store.obligation(c, intent.obligation_id))
        if ob is None:
            raise RuntimeError("ob: row vanished")
        if ob.signed_offline:
            return "offline-signed: import a new attempt"
        pf = self._preflight(ob)
        path: Path | None = None
        try:
            with transaction(self.conn) as c:
                locked = store.lock_obligation(c, ob.id)
                if locked is None:
                    raise RuntimeError("locked: row vanished")
                if locked.cancel_state is not ObligationCancelState.NONE:
                    return f"cancel_state {locked.cancel_state}: no re-sign"
                if store.withdrawals_frozen(c) and not locked.protective:
                    return "frozen"
                cur = store.intent(c, intent.id)
                if cur is None:
                    raise RuntimeError("cur: row vanished")
                if cur.status is not IntentStatus.NOT_EXECUTED or cur.current is not None:
                    return f"intent is {cur.status}"
                fp.hit("gateway.resign.after_obligation_lock")
                tx_bytes, decoded, path = self._sign_and_verify(locked, cur.nonce, pf)
                ids = TxIdentifiers.of(tx_bytes)
                attempt_id = uuid7()
                no = max(a.attempt_no for a in cur.attempts) + 1
                store.insert_attempt(c, attempt_id, cur.id, no, tx_bytes, bytes.fromhex(ids.yap_tx_id),
                                     bytes.fromhex(ids.cometbft_tx_hash), decoded)  # fmt: skip
                if not store.cas_status(c, cur.id, IntentStatus.NOT_EXECUTED, IntentStatus.SIGNED):
                    raise RuntimeError("intent moved while its obligation was locked")
        finally:
            if path is not None:
                path.unlink(missing_ok=True)
        self._journal_attempt(attempt_id)
        logger.info("re-signed %s with the same nonce %d: %s", ob.key, intent.nonce, ids.yap_tx_id)
        return ids.yap_tx_id

    def resign_proven(self, rep: TickReport | None = None) -> list[str]:
        out: list[str] = []
        for it in self._read(lambda c: store.intents_with_status(c, (IntentStatus.NOT_EXECUTED,))):
            if it.sender not in self.keys:
                continue
            try:
                r = self.resign(it)
            except SenderHalted as e:
                r = f"halted: {e}"
            except (FeeRejected, SignedTxMismatch, SigningFailed, ObligationRejected) as e:
                self._alert("signing_refused", intent=str(it.id), error=f"{type(e).__name__}: {e}")
                r = f"refused: {e}"
            except psycopg.errors.CheckViolation as e:
                r = f"database refused: {e.diag.message_primary}"
            if len(r) == 64:
                out.append(r)
            elif rep is not None:
                rep.skipped[str(it.id)] = r
        return out

    def cancel_released(self) -> int:
        """``NOT_EXECUTED → CANCELLED`` once the application cancelled the obligation (its nonce is then re-bound)."""
        n = 0
        with transaction(self.conn) as c:
            rows = c.execute(
                """SELECT i.id FROM chain_intent i JOIN chain_obligation o ON o.id = i.obligation_id
                   WHERE i.status = 'NOT_EXECUTED' AND o.cancel_state = 'CANCELLED'"""
            ).fetchall()
            for (iid,) in rows:
                n += store.cas_status(c, iid, IntentStatus.NOT_EXECUTED, IntentStatus.CANCELLED)
        return n

    # ------------------------------------------------------------------ G5

    def broadcast_intent(self, it: IntentRow, *, force: bool = False) -> str:
        a = it.current
        if a is None:
            return "nothing to send"
        if it.sender in self.halted:
            return "sender halted"
        if not force and it.status is not IntentStatus.SIGNED:
            last = self.last_sent.get(a.yap_tx_id_hex)
            if last is not None and time.monotonic() - last < self.rebroadcast_s:
                return "recently sent"
        if self.journal.attempt_bytes(a.yap_tx_id_hex) is None:
            self._journal_attempt(a.id)  # never broadcast bytes that are not journaled
        if self.journal.attempt_bytes(a.yap_tx_id_hex) != a.signed_bytes:
            raise JournalError(f"journaled bytes of {a.yap_tx_id_hex} differ from the database")
        with transaction(self.conn) as c:  # G5: lock, check, release; the send happens outside any transaction
            ob = store.lock_obligation(c, it.obligation_id)
            if ob is None:
                raise RuntimeError("ob: row vanished")
            if ob.cancel_state is not ObligationCancelState.NONE:
                return f"cancel_state {ob.cancel_state}: not sent"
            if store.withdrawals_frozen(c) and not ob.protective:
                return "frozen: not sent"
            cur = store.intent(c, it.id)
            if cur is None or cur.status not in OPEN_STATUSES or cur.current is None or cur.current.id != a.id:
                return "intent moved"
            status = cur.status
        fp.hit("gateway.before_broadcast")
        out = self.broadcaster.send(a.signed_bytes)  # identical bytes only
        self.last_sent[a.yap_tx_id_hex] = time.monotonic()
        fp.hit("gateway.after_broadcast")
        self._record_outcome(it.id, status, out)
        return str(out.kind) + (f" {out.code_name}" if out.code_name else "")

    def _record_outcome(self, intent_id: UUID, status: IntentStatus, out: SubmitOutcome) -> None:
        with transaction(self.conn) as c:
            if out.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN):
                if status is not IntentStatus.BROADCAST:
                    store.cas_status(c, intent_id, status, IntentStatus.BROADCAST)
            elif out.kind is SubmitKind.DEFINITELY_NOT_SENT:
                pass  # nothing left this process: the state does not move
            else:  # REJECTED at CheckTx (ERR_EXPIRED, ERR_NONCE, …) or a lost answer: never "failed" (R-4)
                if status is IntentStatus.SIGNED and store.cas_status(c, intent_id, status, IntentStatus.BROADCAST):
                    status = IntentStatus.BROADCAST
                if status is IntentStatus.BROADCAST:
                    store.cas_status(c, intent_id, status, IntentStatus.UNKNOWN)

    def broadcast_pending(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for it in self._read(lambda c: store.intents_with_status(c, OPEN_STATUSES)):
            a = it.current
            if a is not None:
                out[a.yap_tx_id_hex] = self.broadcast_intent(it)
        return out

    # ------------------------------------------------------------------ confirmation

    def _halt_intent(self, it: IntentRow, foreign: str) -> str:
        reason = f"foreign transaction {foreign} executed at nonce {it.nonce} of {it.sender}"
        with transaction(self.conn) as c:
            store.halt_intent(c, it.id, reason)
        with transaction(self.conn) as c:  # its own transaction: no other domain lock held (contract §7)
            store.raise_freeze(c, reason)
        self._halt_sender(it.sender, reason)
        return "HALTED"

    def confirm(self, it: IntentRow) -> str:
        """Classify one open intent from the own node. Missing or ambiguous answers change nothing."""
        own = it.own_tx_ids
        ex = self.adapter.executed(it.sender, it.nonce)
        if ex.exists and ex.yap_tx_id is not None:
            if ex.yap_tx_id in own:
                return "executed"  # the watcher records the block and sets FINAL (this service never does)
            return self._halt_intent(it, ex.yap_tx_id)
        ident = self.check_network()
        acct = self.adapter.account(it.sender)
        if acct.nonce > it.nonce:  # used meanwhile: by us (the answer raced) or by someone else
            ex2 = self.adapter.executed(it.sender, it.nonce)
            if ex2.exists and ex2.yap_tx_id is not None:
                return "executed" if ex2.yap_tx_id in own else self._halt_intent(it, ex2.yap_tx_id)
            return "ambiguous"
        a = it.current
        if a is None:
            return "no live attempt"
        if ident.last_block_time_ms <= a.expires_at_ms or acct.height < ident.height:
            return "pending"
        ex3 = self.adapter.executed(it.sender, it.nonce)
        if ex3.exists and ex3.yap_tx_id is not None:
            return "executed" if ex3.yap_tx_id in own else self._halt_intent(it, ex3.yap_tx_id)
        if ex3.answered_height < ident.height:
            return "pending"
        # F3: a final block with T > expires_at_ms at height H, nonce(sender) ≤ n read at a height ≥ H, not executed
        with transaction(self.conn) as c:
            if not store.record_proof(c, a.id, ident.height, ident.last_block_time_ms, acct.nonce):
                return "proof raced"
            # SIGNED (never sent, or unknown whether) goes straight to NOT_EXECUTED (revision 0005)
            if not store.cas_status(c, it.id, it.status, IntentStatus.NOT_EXECUTED):
                raise RuntimeError(f"intent {it.id} moved during its proof")
        self.journal.append("state", {"yap_tx_id": a.yap_tx_id_hex, "proof": {
            "height": ident.height, "block_time_ms": ident.last_block_time_ms, "nonce": acct.nonce}})  # fmt: skip
        logger.info("non-execution proof for %s at height %d", a.yap_tx_id_hex, ident.height)
        return "NOT_EXECUTED"

    def confirm_open(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for it in self._read(lambda c: store.intents_with_status(c, OPEN_STATUSES)):
            try:
                out[str(it.id)] = self.confirm(it)
            except ChainUnavailable:
                out[str(it.id)] = "own node unavailable"
                break
        return out

    # ------------------------------------------------------------------ pre-signed (cold) transfers

    def import_presigned(self, obligation_id: UUID, tx_bytes: bytes) -> str:
        """Import an offline-signed transaction of a ``signed_offline`` obligation (cold → hot; the gateway never holds
        the cold key). Verified like the gateway's own signatures (G2) against the obligation; the nonce must be
        the sender's next (or the intent's, for a replacement after a proof). Then journaled and broadcast by the
        normal path."""
        ob = self._read(lambda c: store.obligation(c, obligation_id))
        if ob is None or not ob.signed_offline:
            raise ImportRejected("only signed_offline obligations take pre-signed bytes")
        if ob.sender in self.halted:
            raise SenderHalted(f"{ob.sender}: {self.halted[ob.sender]}")
        from yapbet_gateway.decoder import DecodeError, decode_signed_tx  # noqa: PLC0415

        try:
            raw = decode_signed_tx(tx_bytes)
        except DecodeError as e:
            raise ImportRejected(f"not a signed transaction: {e}") from e
        ident = self.check_network()
        creates = ob.recipient is not None and not self.adapter.account(ob.recipient).exists
        try:
            self.fee_policy.check(raw.fee, creates)
        except FeeRejected as e:
            raise ImportRejected(str(e)) from e
        if raw.fee > ob.max_fee:
            raise ImportRejected(f"fee {raw.fee} above max_fee {ob.max_fee}")
        if not ident.last_block_time_ms < raw.expires_at_ms <= ident.last_block_time_ms + self.pin_params.max_tx_ttl_ms:
            raise ImportRejected("the admission window is not open at the node's latest block")
        intended = IntendedTx(chain_id=self.expected.chain_id, sender=ob.sender, nonce=raw.nonce, fee=raw.fee,
                              expires_at_ms=raw.expires_at_ms, payload_type="transfer", amount=ob.amount,
                              recipient=ob.recipient, memo=ob.memo)  # fmt: skip
        try:
            tx = verify_signed_tx(tx_bytes, intended, hrp=self.hrp, params=self.pin_params)
        except SignedTxMismatch as e:
            raise ImportRejected(f"pre-signed bytes differ from the obligation in {', '.join(e.fields)}") from e
        decoded = self._decoded_fields(tx)
        ids = TxIdentifiers.of(tx_bytes)
        attempt_id = uuid7()
        with transaction(self.conn) as c:
            locked = store.lock_obligation(c, obligation_id)
            if locked is None:
                raise RuntimeError("locked: row vanished")
            if locked.cancel_state is not ObligationCancelState.NONE:
                raise ImportRejected(f"obligation is {locked.cancel_state}")
            if store.withdrawals_frozen(c) and not locked.protective:
                raise ImportRejected("signing is frozen (withdrawals_frozen)")
            it = store.intent_of(c, obligation_id)
            if it is None:
                nonce, rebound = store.allocate_nonce(c, locked.sender)
                if nonce != raw.nonce:
                    raise ImportRejected(f"signed with nonce {raw.nonce}; the sender's next nonce is {nonce}")
                self._assert_nonce_free(c, locked.sender, nonce)
                intent_id = uuid7()
                store.bind_intent(c, intent_id, obligation_id, locked.sender, nonce, rebound)
                store.insert_attempt(c, attempt_id, intent_id, 1, tx_bytes, bytes.fromhex(ids.yap_tx_id),
                                     bytes.fromhex(ids.cometbft_tx_hash), decoded)  # fmt: skip
                store.cas_status(c, intent_id, IntentStatus.PLANNED, IntentStatus.SIGNED)
            elif it.status is IntentStatus.NOT_EXECUTED and it.current is None:
                if raw.nonce != it.nonce:
                    raise ImportRejected(f"a replacement keeps the nonce {it.nonce}")
                no = max(a.attempt_no for a in it.attempts) + 1
                store.insert_attempt(c, attempt_id, it.id, no, tx_bytes, bytes.fromhex(ids.yap_tx_id),
                                     bytes.fromhex(ids.cometbft_tx_hash), decoded)  # fmt: skip
                store.cas_status(c, it.id, IntentStatus.NOT_EXECUTED, IntentStatus.SIGNED)
            else:
                raise ImportRejected(f"obligation already has an attempt that may execute ({it.status})")
        self._journal_attempt(attempt_id)
        return ids.yap_tx_id
