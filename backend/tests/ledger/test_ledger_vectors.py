"""Independent vectors LED-01…LED-26 (docs/spec/vectors/economics/ledger-flows.json) replayed on PostgreSQL 18.

Every case runs against a fresh database. Per step: the chain events become ``chain_tx`` rows (owner standing in
for the gateway's watcher; own outbound transactions execute the attempt the step's lifecycle hook signed), the
lifecycle of the wallet rows that are not ledger postings (approval, obligation, intent, attempts, proofs,
cancellations — streams B and C) is driven by small per-case hooks, and every expected posting is produced by the
service that owns it in production: stream A's services (``boundary``, ``grants``, ``escrow``, ``operator``,
``corrections``, ``unclaimed``) for A's kinds, ``posting.post`` with entries computed from the database facts
(``chain_tx``, ``withdrawal``, ``deposit``) for B's and C's kinds, and ``yapbet_canonical.compute_settlement`` (the
reference port) for settlement amounts. Nothing is copied from the vector's expected entries: the vector supplies
only *inputs* (deposit, stake, request, correction and transfer amounts, who is credited by a memo) and is then
compared with what the database holds:

* each posting: kind, key (after substituting real ids for the symbols), entries as a map account → amount;
* each rejected posting: refused by the expected rule, and nothing of it applied;
* the statuses the step names (deposits, withdrawals, obligations, intents, grants, challenges, flags, …);
* ``balances_after`` — every non-zero ledger balance, by vector account name;
* ``reserve_after`` — the mirror ``−(chain_reserve + network_fees)``, the liabilities and operator funds per class,
  the on-chain balances (simulated independently from the chain events) and, for ``PASS``, on chain = mirror.

At the end of each case the watcher cursor is moved past the last block and the full invariant job runs: every
query Q1–Q26 returns nothing and the ``invariant_check_run`` row is ``ok``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest
from yapbet_canonical import compute_settlement

from tests.ledger import fixtures as fx
from tests.ledger.conftest import World
from tests.support import factories as f
from yapbet.db.errors import translate_db_errors
from yapbet.errors import (
    GuardRejected,
    InsufficientBalance,
    LedgerRejected,
    PostingKeyConflict,
    PrivilegeViolation,
)
from yapbet.ledger import boundary, corrections, escrow, grants, naming, operator, unclaimed
from yapbet.ledger.accounts import ledger_totals, mirror_at
from yapbet.ledger.contracts import AccountKind, GrantRefusalReason, GrantStatus, ObligationKind, PostingKind
from yapbet.ledger.invariants import run_invariant_check, violations
from yapbet.ledger.posting import Entry, lock_accounts, post

pytestmark = pytest.mark.db

VECTORS = Path(__file__).resolve().parents[3] / "docs" / "spec" / "vectors" / "economics" / "ledger-flows.json"
DATA = json.loads(VECTORS.read_text(encoding="utf-8"))
CASES = {c["id"]: c for c in DATA["cases"]}
RESERVE = ("hot", "cold", "anchor")

SINGLETON_NAMES = {
    AccountKind.CHAIN_RESERVE: "chain_reserve",
    AccountKind.NETWORK_FEES: "network_fees",
    AccountKind.SUSPENSE_DEPOSIT: "suspense_deposit",
    AccountKind.OPERATOR_EQUITY: "operator_equity",
    AccountKind.GRANT_BUDGET: "operator_equity:grant_budget",
    AccountKind.UNCLAIMED: "operator_equity:unclaimed",
    AccountKind.OPERATOR_FEES: "operator_fees",
}
NAME_KINDS = {v: k for k, v in SINGLETON_NAMES.items()}

# Scenario inputs that the vector states only in prose (titles): withdrawal fee reserves (never-funded address →
# min_fee + account_creation_fee), stake sides, outcomes, challenge terms, grant inviters.
WITHDRAWALS = {  # symbol -> (fee_reserved, fee_waived)
    "w1": (1_000, False), "w2": (1_001_000, False), "w3": (1_001_000, False), "w5": (1_000, False),
    "w6": (1_000, False), "w7": (1_000, False), "w17": (1_001_000, True), "w20": (1_000, False),
    "w21": (1_000, False), "w22": (1_000, False), "w25": (1_001_000, False),
}  # fmt: skip
SIDES = {"p1": "YES", "p2": "YES", "p3": "NO", "pd1": "YES", "pe1": "NO", "pA1": "YES"}
LED19_SIDES = {"p1": "YES", "p2": "NO"}
OUTCOMES = {"LED-05": "YES", "LED-17": "YES", "LED-19": "INVALID", "LED-18": "YES"}
CHALLENGES = {  # (case, symbol) -> (opponent, c)
    ("LED-18", "ch"): ("o", 600_000),
    ("LED-19", "ch"): ("m2", 400_000),
    ("LED-15", "chB"): ("bob", 400_000),
}
COMMUNITY_OF = {"mA": "A", "chB": "B"}


def _inviter(case: str, user: str) -> str:
    if case == "LED-26":
        return "i2" if 11 <= int(user[1:]) <= 20 else "i1"
    return "inviter"


class Replay:
    """The state of one replayed case: symbols ↔ real ids, account names, the simulated chain."""

    def __init__(self, w: World, case: dict[str, Any]) -> None:
        self.w = w
        self.case = case
        self.cid: str = case["id"]
        self.sym: dict[str, str] = {}  # vector symbol -> real key token
        self.users: dict[str, UUID] = {}
        self.names: dict[UUID, str] = {v: SINGLETON_NAMES[k] for k, v in w.accounts.items()}
        self.txs: dict[str, bytes] = {}
        self.deposits: dict[str, UUID] = {}
        self.communities: dict[str, UUID] = {}
        self.markets: dict[str, UUID] = {}
        self.challenges: dict[str, UUID] = {}
        self.withdrawals: dict[str, fx.Withdrawal] = {}
        self.obligations: dict[str, UUID] = {}
        self.awaiting: dict[tuple[str, str | None], fx.Attempt] = {}
        self.deferred: list[dict[str, Any]] = []
        self.onchain = dict.fromkeys(RESERVE, 0)
        self.current_w: fx.Withdrawal | None = None
        self.current_ob: UUID | None = None
        self.last_deposit: UUID | None = None
        self.checked_rejections = 0
        self.checked_postings = 0

    # --- names and symbols ------------------------------------------------------------------------------------

    def user(self, name: str) -> UUID:
        if name not in self.users:
            with self.w.tx() as tx:
                uid = f.create_user(tx)
                member = tx.execute(
                    "SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (uid,)
                ).fetchone()[0]
            self.users[name] = uid
            self.sym[name] = str(uid)
            self.names[member] = f"member:{name}"
        return self.users[name]

    def member_account(self, name: str) -> UUID:
        uid = self.user(name)
        return self.scalar("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (uid,))

    def scalar(self, query: str, params: Any = None) -> Any:
        return self.w.scalar(query, params)

    def key(self, symbolic: str) -> str:
        return ":".join(self.sym.get(part, part) for part in symbolic.split(":"))

    def community(self, symbol: str) -> UUID:
        if symbol not in self.communities:
            creator = self.user(f"creator-{symbol}")
            with self.w.tx() as tx:
                self.communities[symbol] = fx.community(tx, creator)
        return self.communities[symbol]

    def market(self, symbol: str) -> UUID:
        if symbol not in self.markets:
            cid = self.community(COMMUNITY_OF.get(symbol, "C"))
            with self.w.tx() as tx:
                mid = fx.market(tx, cid, self.users[f"creator-{COMMUNITY_OF.get(symbol, 'C')}"])
                acc = tx.execute("SELECT id FROM ledger_account WHERE market_id = %s", (mid,)).fetchone()[0]
            self.markets[symbol] = mid
            self.sym[symbol] = str(mid)
            self.names[acc] = f"market:{symbol}"
        return self.markets[symbol]

    def challenge(self, symbol: str, proposer: str, a: int) -> UUID:
        if symbol not in self.challenges:
            opponent, c = CHALLENGES[(self.cid, symbol)]
            cid = self.community(COMMUNITY_OF.get(symbol, "C"))
            with self.w.tx() as tx:
                for name in (proposer, opponent):
                    fx.join(tx, cid, self.user(name))
                chid = fx.challenge(tx, cid, self.user(proposer), self.user(opponent), a=a, c=c)
                acc = tx.execute("SELECT id FROM ledger_account WHERE challenge_id = %s", (chid,)).fetchone()[0]
            self.challenges[symbol] = chid
            self.sym[symbol] = str(chid)
            self.names[acc] = f"challenge:{symbol}"
        return self.challenges[symbol]

    # --- the chain ----------------------------------------------------------------------------------------------

    def chain_event(self, ev: dict[str, Any]) -> None:
        frm, to, amount = ev["from"], ev.get("to"), int(ev["amount"])
        fee = int(ev.get("fee", 0)) if frm in RESERVE else 0
        if to in RESERVE:
            self.onchain[to] += amount
        if frm in RESERVE:
            self.onchain[frm] -= amount + fee
        if ev.get("watcher") in ("NOT_YET_OBSERVED", "MISSED"):
            self.deferred.append(ev)
        else:
            self.observe(ev)

    def observe(self, ev: dict[str, Any]) -> None:
        """The watcher records the event (``chain_tx``; an own attempt's execution also makes its intent FINAL)."""
        frm, to, amount = ev["from"], ev.get("to"), int(ev["amount"])
        if frm not in RESERVE:
            self.txs[ev["tx"]] = self.w.chain.inbound(frm, to, amount, height=ev["height"])
        elif (frm, to) in self.awaiting:
            att = self.awaiting.pop((frm, to))
            assert att.fee == ev["fee"], "the scenario signs the fee that executes"
            self.txs[ev["tx"]] = self.w.chain.execute(att, amount=amount, height=ev["height"])
        else:  # a foreign transaction from R (key misuse): recorded, matching no intent (ACC-18)
            sender = self.w.chain.address(frm)
            nonce = self.scalar("SELECT count(*) FROM chain_tx WHERE sender = %s", (sender,))
            self.txs[ev["tx"]] = self.w.chain.record(
                sender=frm, recipient=to, amount=amount, fee=int(ev["fee"]), nonce=int(nonce), height=ev["height"]
            )
        self.sym[ev["tx"]] = self.txs[ev["tx"]].hex()

    def flush_deferred(self) -> None:
        for ev in self.deferred:
            self.observe(ev)
        self.deferred.clear()

    # --- wallet lifecycle stand-ins (streams B and C) -----------------------------------------------------------

    def approve(self, w: fx.Withdrawal, *, sign_fee: int | None, broadcast: bool = True) -> fx.Attempt | None:
        with self.w.tx() as tx:
            tx.execute("UPDATE withdrawal SET status = 'APPROVED', approved_at = yb_now() WHERE id = %s", (w.id,))
            w.obligation_id = fx.obligation(
                tx, kind="WITHDRAWAL", key=naming.withdrawal_obligation(w.id), sender=self.w.reserve.hot,
                recipient=w.address, amount=w.net, max_fee=w.fee_reserved, withdrawal_id=w.id,
            )  # fmt: skip
        self.current_ob = w.obligation_id
        if sign_fee is None:
            return None
        att = self.sign(w, sign_fee, broadcast=broadcast)
        with self.w.tx() as tx:
            tx.execute("UPDATE withdrawal SET status = 'SENT', sent_at = yb_now() WHERE id = %s", (w.id,))
        return att

    def sign(self, w: fx.Withdrawal, fee: int, *, broadcast: bool = True) -> fx.Attempt:
        assert w.obligation_id is not None
        att = self.w.chain.sign(w.obligation_id, fee=fee, broadcast=broadcast)
        w.attempts.append(att)
        self.awaiting[("hot", "user-wallet")] = att
        return att

    def request_cancel(self, obligation_id: UUID, reason: str, withdrawal: fx.Withdrawal | None = None) -> None:
        with self.w.tx() as tx:
            tx.execute(
                """UPDATE chain_obligation SET cancel_state = 'CANCEL_REQUESTED', cancel_reason = %s,
                          cancel_requested_at = yb_now(), cancel_actor_user_id = %s WHERE id = %s""",
                (reason, self.w.operator, obligation_id),
            )
            if withdrawal is not None:
                tx.execute(
                    """UPDATE withdrawal SET status = 'CANCEL_PENDING_PROOF', cancel_requested_at = yb_now(),
                              cancel_reason = %s WHERE id = %s""",
                    (reason, withdrawal.id),
                )

    def complete_cancel(self, obligation_id: UUID, att: fx.Attempt | None) -> None:
        """Proof of non-execution (if signed), obligation CANCELLED, then the gateway cancels the intent."""
        if att is not None:
            self.w.chain.prove_not_executed(att)
        with self.w.tx() as tx:
            tx.execute("UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancelled_at = yb_now() WHERE id = %s",
                       (obligation_id,))  # fmt: skip
        if att is not None:
            self.w.chain.set_intent(att.intent_id, "CANCELLED")

    def return_obligation(self, tx_symbol: str, *, fee: int = f.MIN_FEE) -> UUID:
        tid = self.txs[tx_symbol]
        amount, sender = (
            self.w.scalar("SELECT amount FROM chain_tx WHERE yap_tx_id = %s", (tid,)),
            self.w.scalar("SELECT sender FROM chain_tx WHERE yap_tx_id = %s", (tid,)),
        )
        with translate_db_errors(), self.w.tx() as tx:
            oid = fx.obligation(
                tx, kind="DEPOSIT_RETURN", key=naming.deposit_return_obligation(tid), sender=self.w.reserve.hot,
                recipient=sender, amount=int(amount) - fee, max_fee=fee, deposit_id=self.deposits[tx_symbol],
                created_by=self.w.operator,
            )  # fmt: skip
        self.obligations[tx_symbol] = oid
        self.current_ob = oid
        return oid

    def transfer_obligation(  # noqa: PLR0917 - (symbol, from, to, amount, purpose, fee) read like the vector
        self, symbol: str, frm: str, to: str, amount: int, purpose: str, fee: int, *, sign: bool = True
    ) -> fx.Attempt | None:
        ref = str(uuid7())
        self.sym[symbol] = ref
        with self.w.tx() as tx:
            oid = fx.obligation(
                tx, kind="RESERVE_TRANSFER", key=naming.obligation(ObligationKind.RESERVE_TRANSFER, ref),
                sender=self.w.chain.address(frm), recipient=self.w.chain.address(to), amount=amount, max_fee=fee,
                transfer_purpose=purpose, signed_offline=frm == "cold", created_by=self.w.operator,
            )  # fmt: skip
        self.obligations[symbol] = oid
        self.current_ob = oid
        if not sign:
            return None
        att = self.w.chain.sign(oid, fee=fee)
        self.awaiting[(frm, to)] = att
        return att

    def raise_reserve_freezes(self) -> None:
        """Stand-in for C's reconcile on SHORTFALL (gateway role; here the owner): three flags, cause RESERVE_SHORTFALL."""
        for flag in ("withdrawals_frozen", "settlement_frozen", "exposure_frozen"):
            self.w.owner.execute(
                """INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by)
                   VALUES (%s, true, 'reconcile SHORTFALL (test stand-in)', 'RESERVE_SHORTFALL', 'gateway')
                   ON CONFLICT (name) DO UPDATE SET active = true, cause = 'RESERVE_SHORTFALL'""",
                (flag,),
            )

    def lift_freezes(self) -> None:
        """Stand-in for the operator lift after a PASS (C's ``freeze.lift``)."""
        self.w.owner.execute("UPDATE yapbet.system_flag SET active = false")

    # --- postings ----------------------------------------------------------------------------------------------

    def entries_of(self, posting_id: UUID) -> dict[str, int]:
        with self.w.pool.connection() as conn:
            rows = conn.execute("SELECT account_id, amount FROM entry WHERE posting_id = %s", (posting_id,)).fetchall()
        return {self.names.get(a, str(a)): int(m) for a, m in rows}

    def compare(self, expected: dict[str, Any], posting_id: UUID) -> None:
        with self.w.pool.connection() as conn:
            kind, key = conn.execute(
                "SELECT kind, idempotency_key FROM posting WHERE id = %s", (posting_id,)
            ).fetchone()
        want = {e["account"]: e["amount"] for e in expected["entries"]}
        assert (kind, key) == (expected["kind"], self.key(expected["key"])), expected
        assert self.entries_of(posting_id) == want, (expected["key"], self.entries_of(posting_id), want)
        self.checked_postings += 1

    def apply(self, postings: list[dict[str, Any]]) -> None:
        i = 0
        while i < len(postings):
            p = postings[i]
            handler: Callable[[dict[str, Any], list[dict[str, Any]]], list[UUID]] = getattr(self, f"do_{p['kind']}")
            ids = handler(p, postings[i + 1 :])
            for offset, pid in enumerate(ids):
                self.compare(postings[i + offset], pid)
            i += len(ids)

    def _credited(self, p: dict[str, Any]) -> str:
        """The account a vector posting credits (an *input*: who a memo, an attribution or a decision names)."""
        positive = [e["account"] for e in p["entries"] if e["amount"] > 0]
        return positive[0]

    def _amount(self, p: dict[str, Any], account: str) -> int:
        return next(abs(e["amount"]) for e in p["entries"] if e["account"] == account)

    def _tx_amount(self, tid: bytes) -> tuple[int, int]:
        with self.w.pool.connection() as conn:
            row = conn.execute("SELECT amount, fee FROM chain_tx WHERE yap_tx_id = %s", (tid,)).fetchone()
        return int(row[0]), int(row[1])

    def do_DEPOSIT_CREDIT(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        parts = p["key"].split(":")
        sym, member = parts[1], self._credited(p).split(":", 1)[1]
        uid, tid = self.user(member), self.txs[sym]
        amount, _ = self._tx_amount(tid)
        acc = self.member_account(member)
        with translate_db_errors(), self.w.tx() as tx:
            if len(parts) == 3:  # suspense attribution by staff
                did = self.deposits[sym]
                tx.execute(
                    """UPDATE deposit SET status = 'CREDITED', user_id = %s, attributed_by_user_id = %s,
                              updated_at = now() WHERE id = %s""",
                    (uid, self.w.operator, did),
                )
                sus = self.w.accounts[AccountKind.SUSPENSE_DEPOSIT]
                r = post(tx, PostingKind.DEPOSIT_CREDIT, naming.deposit_attribution(tid),
                         [Entry(sus, -amount), Entry(acc, amount)], user_id=uid, deposit_id=did)  # fmt: skip
            else:
                did = fx.deposit(tx, tid, status="CREDITED", user_id=uid)
                self.deposits[sym] = did
                cr = self.w.accounts[AccountKind.CHAIN_RESERVE]
                r = post(tx, PostingKind.DEPOSIT_CREDIT, naming.deposit_arrival(tid),
                         [Entry(cr, -amount), Entry(acc, amount)], user_id=uid, deposit_id=did, yap_tx_id=tid)  # fmt: skip
        self.last_deposit = did
        return [r.id]

    def do_DEPOSIT_SUSPENSE(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        sym = p["key"].split(":")[1]
        tid = self.txs[sym]
        amount, _ = self._tx_amount(tid)
        cr, sus = self.w.accounts[AccountKind.CHAIN_RESERVE], self.w.accounts[AccountKind.SUSPENSE_DEPOSIT]
        with translate_db_errors(), self.w.tx() as tx:
            did = fx.deposit(tx, tid, status="SUSPENSE")
            r = post(tx, PostingKind.DEPOSIT_SUSPENSE, naming.deposit_arrival(tid),
                     [Entry(cr, -amount), Entry(sus, amount)], deposit_id=did, yap_tx_id=tid)  # fmt: skip
        self.deposits[sym] = did
        self.last_deposit = did
        return [r.id]

    def do_DEPOSIT_RETURN(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        sym = p["key"].split(":")[1]
        did, oid = self.deposits[sym], self.obligations[sym]
        dep_amount, _ = self._tx_amount(self.txs[sym])
        ret = bytes(self.scalar("SELECT final_yap_tx_id FROM chain_intent WHERE obligation_id = %s", (oid,)))
        amount, fee = self._tx_amount(ret)
        sus, cr, nf = (self.w.accounts[k] for k in (AccountKind.SUSPENSE_DEPOSIT, AccountKind.CHAIN_RESERVE,
                                                    AccountKind.NETWORK_FEES))  # fmt: skip
        with translate_db_errors(), self.w.tx() as tx:
            tx.execute("UPDATE deposit SET status = 'RETURNED', updated_at = now() WHERE id = %s", (did,))
            r = post(tx, PostingKind.DEPOSIT_RETURN, naming.deposit_return(self.txs[sym]),
                     [Entry(sus, -dep_amount), Entry(cr, amount), Entry(nf, fee)],
                     deposit_id=did, obligation_id=oid, yap_tx_id=ret)  # fmt: skip
        self.last_deposit = did
        return [r.id]

    def _funding(self, p: dict[str, Any]) -> list[UUID]:
        sym = p["key"].split(":")[1]
        purpose = {"operator_equity:grant_budget": "GRANT_BUDGET", "operator_fees": "OPERATOR_FEES",
                   "operator_equity": "OPERATOR_EQUITY"}[self._credited(p)]  # fmt: skip
        with translate_db_errors(), self.w.tx() as tx:
            did = fx.deposit(tx, self.txs[sym], purpose=purpose, status="CREDITED")
            r = boundary.post_deposit_funding(tx, did)
        self.deposits[sym] = did
        return [r.id]

    def do_GRANT_BUDGET_FUNDING(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        return self._funding(p)

    def do_OPERATOR_FUNDING(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        return self._funding(p)

    def claim(self, name: str) -> grants.GrantOutcome:
        uid, inviter = self.user(name), self.user(_inviter(self.cid, name))
        with translate_db_errors(), self.w.tx() as tx:
            return grants.claim_welcome_grant(tx, user_id=uid, invitation_id=uuid4(), inviter_user_id=inviter)

    def do_GRANT(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        outcome = self.claim(p["key"].split(":")[1])
        assert outcome.status is GrantStatus.CREDITED and outcome.posting_id is not None, outcome
        return [outcome.posting_id]

    def do_STAKE(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        psym = p["key"].split(":")[1]
        msym = next(e["account"] for e in p["entries"] if e["account"].startswith("market:")).split(":")[1]
        member = next(e["account"] for e in p["entries"] if e["account"].startswith("member:")).split(":")[1]
        amount, mid = self._amount(p, f"market:{msym}"), self.market(msym)
        cid, uid = self.communities[COMMUNITY_OF.get(msym, "C")], self.user(member)
        side = (LED19_SIDES if self.cid == "LED-19" else SIDES)[psym]
        with translate_db_errors(), self.w.tx() as tx:
            fx.join(tx, cid, uid)
            pid, _ = fx.prediction(tx, mid, cid, uid, side, amount)
            r = escrow.stake(tx, market_id=mid, community_id=cid, user_id=uid, prediction_id=pid, amount=amount)
        self.sym[psym] = str(pid)
        return [r.id]

    def _settle_market(self, p: dict[str, Any]) -> list[UUID]:
        msym = p["key"].split(":")[1]
        mid = self.markets[msym]
        cid = self.communities[COMMUNITY_OF.get(msym, "C")]
        outcome = OUTCOMES[self.cid]
        with translate_db_errors(), self.w.tx() as tx:
            summary, lines = compute_settlement(fx.market_leaves(tx, mid), outcome, None)
            kind = PostingKind.SETTLEMENT if summary.kind == "WINNER" else PostingKind.REFUND
            payouts = {UUID(ln["participant"]): int(ln["amount"]) for ln in lines}
            r = escrow.settle_escrow(tx, kind, community_id=cid, market_id=mid, payouts=payouts)
            fx.settle_market_rows(tx, market_id=mid, community_id=cid, outcome=outcome, summary=summary, lines=lines,
                                  posting_id=r.id)  # fmt: skip
        return [r.id]

    def _settle_challenge(self, p: dict[str, Any]) -> list[UUID]:
        csym = p["key"].split(":")[1]
        chid = self.challenges[csym]
        cid = self.communities[COMMUNITY_OF.get(csym, "C")]
        with translate_db_errors(), self.w.tx() as tx:
            side, a_matched, fv, proposer, opponent = tx.execute(
                "SELECT proposer_side, a_matched, f, proposer_user_id, opponent_user_id FROM challenge WHERE id = %s",
                (chid,),
            ).fetchone()
            outcome = OUTCOMES[self.cid]
            winner = proposer if outcome == side else opponent
            total = int(a_matched) + int(fv)
            r = escrow.settle_escrow(tx, PostingKind.SETTLEMENT, community_id=cid, challenge_id=chid,
                                     payouts={winner: total})  # fmt: skip
            sid = uuid7()
            tx.execute(
                """INSERT INTO settlement (id, community_id, challenge_id, settlement_kind, settlement_reason, outcome,
                          scored, total, eligible_total, late_refund_total, winning_pool, losing_pool, residual,
                          posting_id, input_commitment, output_commitment, t)
                   VALUES (%s, %s, %s, 'WINNER', 'WINNER', %s, false, %s, %s, 0, %s, %s, 0, %s, %s, %s, now())""",
                (sid, cid, chid, outcome, total, total, int(a_matched) if winner == proposer else int(fv),
                 int(fv) if winner == proposer else int(a_matched), r.id, b"\x01" * 32, b"\x02" * 32),
            )  # fmt: skip
            for user, stake, amount in ((proposer, int(a_matched), total if winner == proposer else 0),
                                        (opponent, int(fv), total if winner == opponent else 0)):  # fmt: skip
                tx.execute(
                    """INSERT INTO settlement_line (settlement_id, user_id, stake_total, eligible_stake, payout, amount)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (sid, user, stake, stake, amount, amount),
                )
            tx.execute(
                """UPDATE challenge SET status = 'SETTLED', ended_at = now(), next_due_at = NULL, last_event_at = now()
                    WHERE id = %s""",
                (chid,),
            )
        return [r.id]

    def do_SETTLEMENT(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        return self._settle_challenge(p) if p["key"].startswith("challenge:") else self._settle_market(p)

    def do_REFUND(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        return self._settle_market(p)

    def do_CHALLENGE_LOCK(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        csym = p["key"].split(":")[1]
        proposer = next(e["account"] for e in p["entries"] if e["amount"] < 0).split(":", 1)[1]
        a = self._amount(p, f"challenge:{csym}")
        chid = self.challenge(csym, proposer, a)
        with translate_db_errors(), self.w.tx() as tx:
            r = escrow.challenge_lock(tx, challenge_id=chid, community_id=self.communities[COMMUNITY_OF.get(csym, "C")],
                                      proposer_id=self.user(proposer), a=a)  # fmt: skip
        return [r.id]

    def do_CHALLENGE_ACCEPT(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        csym = p["key"].split(":")[1]
        chid = self.challenges[csym]
        opponent = next(e["account"] for e in p["entries"] if e["amount"] < 0).split(":", 1)[1]
        fv = self._amount(p, f"challenge:{csym}")
        with translate_db_errors(), self.w.tx() as tx:
            a, c, proposer = tx.execute(
                "SELECT a, c, proposer_user_id FROM challenge WHERE id = %s", (chid,)
            ).fetchone()
            a_matched = int(a) * fv // int(c)  # A = floor(a·F/c), unbounded integers (accounting §6)
            tx.execute(
                """UPDATE challenge SET status = 'ACCEPTED', f = %s, a_matched = %s, accepted_at = now(),
                          last_event_at = now() WHERE id = %s""",
                (fv, a_matched, chid),
            )
            accepted, released = escrow.challenge_accept(
                tx, challenge_id=chid, community_id=self.communities[COMMUNITY_OF.get(csym, "C")],
                opponent_id=self.user(opponent), proposer_id=proposer, f=fv, release=int(a) - a_matched,
            )  # fmt: skip
        return [accepted.id] + ([released.id] if released is not None else [])

    def do_CHALLENGE_RELEASE(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        csym = p["key"].split(":")[1]
        chid = self.challenges[csym]
        with translate_db_errors(), self.w.tx() as tx:
            a, proposer = tx.execute("SELECT a, proposer_user_id FROM challenge WHERE id = %s", (chid,)).fetchone()
            tx.execute(
                """UPDATE challenge SET status = 'DECLINED', ended_at = now(), next_due_at = NULL, last_event_at = now()
                    WHERE id = %s""",
                (chid,),
            )
            r = escrow.challenge_release(tx, challenge_id=chid, community_id=self.communities[COMMUNITY_OF.get(csym, "C")],
                                         proposer_id=proposer, amount=int(a))  # fmt: skip
        return [r.id]

    def do_WITHDRAWAL_REQUEST(self, p: dict[str, Any], rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        wsym = p["key"].split(":")[1]
        member = next(e["account"] for e in p["entries"] if e["amount"] < 0).split(":", 1)[1]
        gross = self._amount(p, f"member:{member}")
        fee_reserved, waived = WITHDRAWALS[wsym]
        uid, acc = self.user(member), self.member_account(member)
        fees = self.w.accounts[AccountKind.OPERATOR_FEES]
        with translate_db_errors(), self.w.tx() as tx:
            w = fx.withdrawal(tx, uid, self.w.chain.address("user-wallet"), gross=gross, fee_reserved=fee_reserved,
                              fee_waived=waived)  # fmt: skip
            self.withdrawals[wsym], self.current_w = w, w
            self.sym[wsym] = str(w.id)
            self.names[w.pending] = f"pending_withdrawal:{wsym}"
            lock_accounts(tx, [acc, w.pending, *([fees] if waived else [])])
            ids = [post(tx, PostingKind.WITHDRAWAL_REQUEST, naming.withdrawal(w.id, "request"),
                        [Entry(acc, -gross), Entry(w.pending, gross)], user_id=uid, withdrawal_id=w.id).id]  # fmt: skip
            if waived:
                assert rest and rest[0]["kind"] == "FEE_WAIVER"
                ids.append(post(tx, PostingKind.FEE_WAIVER, naming.withdrawal(w.id, "fee-waiver"),
                                [Entry(fees, -fee_reserved), Entry(w.pending, fee_reserved)],
                                user_id=uid, withdrawal_id=w.id).id)  # fmt: skip
        return ids

    def do_WITHDRAWAL_FINAL(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        w = self.withdrawals[p["key"].split(":")[1]]
        tid = bytes(
            self.scalar("SELECT final_yap_tx_id FROM chain_intent WHERE obligation_id = %s", (w.obligation_id,))
        )
        amount, fee = self._tx_amount(tid)
        cr, nf, fees = (self.w.accounts[k] for k in (AccountKind.CHAIN_RESERVE, AccountKind.NETWORK_FEES,
                                                     AccountKind.OPERATOR_FEES))  # fmt: skip
        member = self.scalar("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (w.user_id,))
        entries = [Entry(w.pending, -(w.gross + (w.fee_reserved if w.fee_waived else 0))), Entry(cr, amount),
                   Entry(nf, fee)]  # fmt: skip
        rest = (w.fee_reserved - fee) if w.fee_waived else (w.gross - w.net - fee)
        if rest > 0:
            entries.append(Entry(fees if w.fee_waived else member, rest))
        with translate_db_errors(), self.w.tx() as tx:
            tx.execute("UPDATE withdrawal SET status = 'FINAL', final_at = yb_now() WHERE id = %s", (w.id,))
            r = post(tx, PostingKind.WITHDRAWAL_FINAL, naming.withdrawal(w.id, "final"), entries, user_id=w.user_id,
                     withdrawal_id=w.id, obligation_id=w.obligation_id, yap_tx_id=tid)  # fmt: skip
        return [r.id]

    def reject_withdrawal(self, w: fx.Withdrawal, reason: str) -> UUID:
        member = self.scalar("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (w.user_id,))
        fees = self.w.accounts[AccountKind.OPERATOR_FEES]
        entries = [Entry(w.pending, -(w.gross + (w.fee_reserved if w.fee_waived else 0))), Entry(member, w.gross)]
        if w.fee_waived:
            entries.append(Entry(fees, w.fee_reserved))
        with translate_db_errors(), self.w.tx() as tx:
            tx.execute(
                "UPDATE withdrawal SET status = 'REJECTED', rejected_at = yb_now(), reject_reason = %s WHERE id = %s",
                (reason, w.id),
            )
            return post(tx, PostingKind.WITHDRAWAL_REJECT, naming.withdrawal(w.id, "reject"), entries,
                        user_id=w.user_id, withdrawal_id=w.id).id  # fmt: skip

    def do_WITHDRAWAL_REJECT(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        w = self.withdrawals[p["key"].split(":")[1]]
        reason = "MEMBER_CANCELLED"
        if w.obligation_id is not None:
            state, cancel_reason = (
                self.scalar("SELECT cancel_state FROM chain_obligation WHERE id = %s", (w.obligation_id,)),
                self.scalar("SELECT cancel_reason FROM chain_obligation WHERE id = %s", (w.obligation_id,)),
            )
            if state == "NONE":  # never signed: cancelled at once under the obligation lock (LED-20)
                with self.w.tx() as tx:
                    tx.execute(
                        """UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancel_reason = 'MEMBER_CANCELLED',
                                  cancel_requested_at = yb_now(), cancelled_at = yb_now(), cancel_actor_user_id = %s
                            WHERE id = %s""",
                        (w.user_id, w.obligation_id),
                    )
            else:
                reason = str(cancel_reason)
        return [self.reject_withdrawal(w, reason)]

    def _obligation_fee(self, p: dict[str, Any]) -> list[UUID]:
        parts = p["key"].split(":")
        oid = self.obligations[parts[2]]
        with translate_db_errors(), self.w.tx() as tx:
            r = boundary.post_obligation_fee(tx, oid)
        return [r.id]

    def do_RESERVE_TRANSFER_FEE(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        return self._obligation_fee(p)

    def do_ANCHOR_FEE(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        return self._obligation_fee(p)

    def do_RESERVE_LOSS(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        tid = self.txs[p["key"].split(":")[1]]
        debit = NAME_KINDS[next(e["account"] for e in p["entries"] if e["amount"] < 0)]
        with translate_db_errors(), self.w.tx() as tx:
            r = operator.record_reserve_loss(tx, yap_tx_id=tid, debit=debit, actor_user_id=self.w.operator,
                                             reason="owner decision: loss absorbed by operator equity (test)")  # fmt: skip
        return [r.id]

    def do_CORRECTION(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        csym = p["key"].split(":")[1]
        member = self._credited(p).split(":", 1)[1]
        cid = uuid7()
        self.sym[csym] = str(cid)
        with translate_db_errors(), self.w.tx() as tx:
            r = corrections.create_correction(
                tx, user_id=self.user(member), amount=self._amount(p, f"member:{member}"),
                reason="proven settlement bug underpaid the member (test)", incident_ref="INC-1",
                created_by_user_id=self.w.operator, correction_id=cid,
            )  # fmt: skip
        return [r.posting_id]

    def do_UNCLAIMED_SWEEP(self, p: dict[str, Any], _rest: list[dict[str, Any]]) -> list[UUID]:  # noqa: N802
        uid = self.user(p["key"].split(":")[1])
        with translate_db_errors(), self.w.tx() as tx:
            r = unclaimed.sweep_forfeit(tx, uid)
        assert r is not None
        return [r.id]

    # --- rejections ----------------------------------------------------------------------------------------------

    def snapshot(self) -> tuple[Any, ...]:
        with self.w.pool.connection() as conn:
            return (
                conn.execute("SELECT count(*) FROM posting").fetchone(),
                conn.execute("SELECT count(*) FROM entry").fetchone(),
                tuple(conn.execute("SELECT id, balance FROM ledger_account ORDER BY id").fetchall()),
            )

    def expect_refused(self, rule: str, attempt: Callable[[], Any], *, accept: tuple[type[BaseException], ...],
                       message: str | None = None) -> None:  # fmt: skip
        """``attempt`` must raise one of ``accept`` (matching ``message``) and leave the ledger unchanged."""
        before = self.snapshot()
        with pytest.raises(accept) as caught:
            attempt()
        if message is not None:
            assert re.search(message, str(caught.value)), (rule, str(caught.value))
        assert self.snapshot() == before, f"{rule}: a refused posting changed the ledger"
        self.checked_rejections += 1

    def reject(self, r: dict[str, Any]) -> None:  # noqa: PLR0912 - one branch per vector rule
        kind, key, rule = r["kind"], r["key"], r["error"]
        db = self.w
        if (kind, rule) == ("DEPOSIT_CREDIT", "DUPLICATE_KEY") and key.endswith(":attribute"):
            sym = key.split(":")[1]
            tid = self.txs[sym]
            amount, _ = self._tx_amount(tid)
            uid = self.scalar("SELECT user_id FROM deposit WHERE id = %s", (self.deposits[sym],))
            acc = self.scalar("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (uid,))
            before = self.snapshot()
            with db.tx() as tx:  # the same attribution again: the existing posting, nothing written
                again = post(tx, PostingKind.DEPOSIT_CREDIT, naming.deposit_attribution(tid),
                             [Entry(db.accounts[AccountKind.SUSPENSE_DEPOSIT], -amount), Entry(acc, amount)],
                             user_id=uid, deposit_id=self.deposits[sym])  # fmt: skip
            assert not again.created and self.snapshot() == before
            self.checked_rejections += 1
        elif (kind, rule) == ("DEPOSIT_CREDIT", "DUPLICATE_KEY"):
            sym = key.split(":")[1]
            tid = self.txs[sym]

            def second_observation() -> None:  # a second watcher instance ingests the same transaction
                with translate_db_errors(), db.tx() as tx:
                    fx.deposit(tx, tid, status="CREDITED", user_id=self.scalar(
                        "SELECT user_id FROM deposit WHERE id = %s", (self.deposits[sym],)))  # fmt: skip

            self.expect_refused(rule, second_observation, accept=(GuardRejected,), message="deposit_yap_tx_id_key")
        elif (kind, rule) == ("DEPOSIT_CREDIT", "NEGATIVE_BALANCE"):
            sym = key.split(":")[1]
            tid = self.txs[sym]
            amount, _ = self._tx_amount(tid)
            uid = self.scalar("SELECT user_id FROM deposit WHERE id = %s", (self.deposits[sym],))
            acc = self.scalar("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (uid,))

            def second_attribution() -> None:
                with translate_db_errors(), db.tx() as tx:
                    post(tx, PostingKind.DEPOSIT_CREDIT, self.key(key),
                         [Entry(db.accounts[AccountKind.SUSPENSE_DEPOSIT], -amount), Entry(acc, amount)],
                         user_id=uid, deposit_id=self.deposits[sym])  # fmt: skip

            # the database refuses it before the balance CHECK: one member credit per deposit (posting_deposit_credit_uq)
            self.expect_refused(rule, second_attribution, accept=(LedgerRejected, InsufficientBalance))
        elif (kind, rule) == ("DEPOSIT_CREDIT", "AMBIGUOUS_OBLIGATION"):
            sym = key.split(":")[1]
            tid, did = self.txs[sym], self.deposits[sym]
            amount, _ = self._tx_amount(tid)
            bob = self.user("bob")

            def attribution_while_return_open() -> None:
                with translate_db_errors(), db.tx() as tx:
                    tx.execute("UPDATE deposit SET status = 'CREDITED', user_id = %s WHERE id = %s", (bob, did))
                    post(tx, PostingKind.DEPOSIT_CREDIT, naming.deposit_attribution(tid),
                         [Entry(db.accounts[AccountKind.SUSPENSE_DEPOSIT], -amount),
                          Entry(self.member_account("bob"), amount)], user_id=bob, deposit_id=did)  # fmt: skip

            self.expect_refused(rule, attribution_while_return_open, accept=(LedgerRejected,), message="ACC-23")
        elif (kind, rule) == ("DEPOSIT_CREDIT", "AMOUNT_MISMATCH"):
            mallory = self.user("mallory")

            def app_forges_a_chain_fact() -> None:
                with translate_db_errors(), db.tx() as tx:
                    tx.execute(
                        """INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender,
                                  recipient, amount, fee, nonce) VALUES (%s, %s, 999, 0, 1, 'TRANSFER', %s, %s, 5, 0, 0)""",
                        (b"\x07" * 32, b"\x08" * 32, f.tyap_address(), db.reserve.hot),
                    )

            self.expect_refused(rule, app_forges_a_chain_fact, accept=(PrivilegeViolation,))
            funding = self.txs["tx-fund-grants"]

            def credit_not_equal_to_the_transaction() -> None:
                with translate_db_errors(), db.tx() as tx:
                    post(tx, PostingKind.DEPOSIT_CREDIT, "deposit:" + "00" * 32,
                         [Entry(db.accounts[AccountKind.CHAIN_RESERVE], -1), Entry(self.member_account("mallory"), 1)],
                         user_id=mallory, deposit_id=self.deposits["tx-fund-grants"], yap_tx_id=funding)  # fmt: skip

            self.expect_refused(rule, credit_not_equal_to_the_transaction, accept=(LedgerRejected,))
        elif (kind, rule) == ("GRANT", "DUPLICATE_KEY"):
            name = key.split(":")[1]
            before = self.snapshot()
            outcome = self.claim(name)
            assert outcome.status is GrantStatus.CREDITED and not outcome.changed and self.snapshot() == before
            uid = self.user(name)

            def other_content_same_key() -> None:
                with translate_db_errors(), db.tx() as tx:
                    post(tx, PostingKind.GRANT, naming.grant(uid),
                         [Entry(db.accounts[AccountKind.GRANT_BUDGET], -1), Entry(self.member_account(name), 1)],
                         user_id=uid, grant_id=outcome.grant_id)  # fmt: skip

            self.expect_refused(rule, other_content_same_key, accept=(PostingKeyConflict,))
        elif kind == "GRANT" and rule in ("BUDGET_EXHAUSTED", "DAILY_CAP", "INVITER_CAP"):
            for name in (key.split(":")[1], _inviter(self.cid, key.split(":")[1])):
                self.user(name)  # accounts exist before the snapshot
            before = self.snapshot()
            outcome = self.claim(key.split(":")[1])
            assert outcome.status is GrantStatus.REFUSED and outcome.refusal_reason is GrantRefusalReason(rule)
            assert outcome.posting_id is None and self.snapshot() == before
            self.checked_rejections += 1
        elif (kind, rule) == ("GRANT", "UNBALANCED"):
            mallory, inviter = self.user("mallory"), self.user("inviter")
            single = self.checked_rejections % 2 == 0  # first: a credit without a debit; second: debit ≠ credit

            def raw_grant() -> None:
                with translate_db_errors(), db.tx() as tx:
                    gid, pid = uuid7(), uuid7()
                    pol = grants.current_policy(tx)
                    assert pol is not None
                    tx.execute(
                        """INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount,
                                  status, t, credited_at) VALUES (%s, %s, %s, %s, %s, %s, 'CREDITED', yb_now(), yb_now())""",
                        (gid, mallory, uuid4(), inviter, pol.version, pol.grant_amount),
                    )
                    tx.execute(
                        """INSERT INTO posting (id, kind, idempotency_key, t, user_id, grant_id)
                           VALUES (%s, 'GRANT', %s, yb_now(), %s, %s)""",
                        (pid, naming.grant(mallory), mallory, gid),
                    )
                    rows = [(self.member_account("mallory"), pol.grant_amount)]
                    if not single:
                        rows.append((db.accounts[AccountKind.GRANT_BUDGET], -pol.grant_amount // 2))
                    for acc, amount in rows:
                        tx.execute("INSERT INTO entry (posting_id, account_id, amount) VALUES (%s, %s, %s)",
                                   (pid, acc, amount))  # fmt: skip

            self.expect_refused(rule, raw_grant, accept=(LedgerRejected,),
                                message="has 1 entries" if single else "does not balance")  # fmt: skip
        elif (kind, rule) == ("STAKE", "SHAPE"):
            px = self.user("mallory")
            mid = self.market("mx")
            cid = self.communities["C"]

            def stake_drawn_on_the_reserve() -> None:
                with translate_db_errors(), db.tx() as tx:
                    fx.join(tx, cid, px)
                    pid, _ = fx.prediction(tx, mid, cid, px, "YES", 10_000)
                    post(tx, PostingKind.STAKE, naming.stake(pid),
                         [Entry(db.accounts[AccountKind.CHAIN_RESERVE], -10_000),
                          Entry(self.scalar("SELECT id FROM ledger_account WHERE market_id = %s", (mid,)), 10_000)],
                         community_id=cid, market_id=mid, prediction_id=pid, user_id=px)  # fmt: skip

            self.expect_refused(rule, stake_drawn_on_the_reserve, accept=(LedgerRejected,), message="invalid shape")
        elif (kind, rule) == ("CORRECTION", "SHAPE"):
            bob = self.user("bob")
            debit = self.member_account("bob") if key.endswith("c2") else db.accounts[AccountKind.CHAIN_RESERVE]
            credit = db.accounts[AccountKind.OPERATOR_EQUITY] if key.endswith("c2") else self.member_account("bob")

            def raw_correction() -> None:
                with translate_db_errors(), db.tx() as tx:
                    cid = uuid7()
                    tx.execute(
                        """INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t)
                           VALUES (%s, %s, 250000, 'a reversal or a reserve-drawn correction', 'INC-2', %s, yb_now())""",
                        (cid, bob, db.operator),
                    )
                    post(tx, PostingKind.CORRECTION, naming.correction(cid),
                         [Entry(debit, -250_000), Entry(credit, 250_000)], user_id=bob, correction_id=cid)  # fmt: skip

            self.expect_refused(rule, raw_correction, accept=(LedgerRejected,), message="invalid shape")
        elif (kind, rule) == ("CORRECTION", "NEGATIVE_BALANCE"):
            equity = db.balance(db.accounts[AccountKind.OPERATOR_EQUITY])

            def above_equity() -> None:
                with translate_db_errors(), db.tx() as tx:
                    corrections.create_correction(tx, user_id=self.user("bob"), amount=equity + 1,
                                                  reason="more than operator equity holds (test)", incident_ref="INC-3",
                                                  created_by_user_id=db.operator)  # fmt: skip

            self.expect_refused(rule, above_equity, accept=(InsufficientBalance,))
        elif (kind, rule) == ("CHALLENGE_LOCK", "NEGATIVE_BALANCE"):
            csym = key.split(":")[1]
            chid = self.challenge(csym, "alice", CHALLENGES[(self.cid, csym)][1])
            cid = self.communities[COMMUNITY_OF[csym]]

            def lock_more_than_available() -> None:
                with translate_db_errors(), db.tx() as tx:
                    escrow.challenge_lock(tx, challenge_id=chid, community_id=cid, proposer_id=self.user("alice"),
                                          a=600_000)  # fmt: skip

            self.expect_refused(rule, lock_more_than_available, accept=(InsufficientBalance,))

            def database_backstop() -> None:  # the same debit without the service's check: the balance CHECK
                with translate_db_errors(), db.tx() as tx:
                    post(tx, PostingKind.CHALLENGE_LOCK, "challenge:backstop:lock",
                         [Entry(self.member_account("alice"), -600_000),
                          Entry(self.scalar("SELECT id FROM ledger_account WHERE challenge_id = %s", (chid,)), 600_000)],
                         community_id=cid, challenge_id=chid, user_id=self.user("alice"))  # fmt: skip

            self.expect_refused(rule, database_backstop, accept=(InsufficientBalance,))
        elif (kind, rule) == ("WITHDRAWAL_REQUEST", "NET_TOO_SMALL"):

            def net_zero() -> None:
                with translate_db_errors(), db.tx() as tx:
                    fx.withdrawal(tx, self.user("alice"), db.chain.address("user-wallet"), gross=r["gross"],
                                  fee_reserved=r["fee_reserved"])  # fmt: skip

            self.expect_refused(rule, net_zero, accept=(GuardRejected,), message="withdrawal_net_check")
        elif (kind, rule) == ("DEPOSIT_RETURN", "NET_TOO_SMALL"):
            self.expect_refused(rule, lambda: self.return_obligation(key.split(":")[1]), accept=(GuardRejected,),
                                message="chain_obligation_amount_check")  # fmt: skip
        elif (kind, rule) == ("WITHDRAWAL_REJECT", "AMBIGUOUS_OBLIGATION"):
            w = self.withdrawals[key.split(":")[1]]
            assert w.obligation_id is not None

            def cancel_the_signed_obligation() -> None:
                with translate_db_errors(), db.tx() as tx:
                    tx.execute("UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancelled_at = now() WHERE id = %s",
                               (w.obligation_id,))  # fmt: skip

            self.expect_refused(rule, cancel_the_signed_obligation, accept=(GuardRejected,), message="ACC-23")
            self.expect_refused(rule, lambda: self.reject_withdrawal(w, "STAFF_REJECTED"), accept=(GuardRejected,),
                                message="needs its obligation CANCELLED")  # fmt: skip

            def release_without_status() -> None:
                member = self.scalar(
                    "SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (w.user_id,)
                )
                with translate_db_errors(), db.tx() as tx:
                    post(tx, PostingKind.WITHDRAWAL_REJECT, naming.withdrawal(w.id, "reject"),
                         [Entry(w.pending, -w.gross), Entry(member, w.gross)], user_id=w.user_id,
                         withdrawal_id=w.id)  # fmt: skip

            self.expect_refused(rule, release_without_status, accept=(LedgerRejected,), message="ACC-23")
        else:  # pragma: no cover - every vector rule is handled above
            raise AssertionError(f"unhandled rejection {r}")

    # --- checks -------------------------------------------------------------------------------------------------

    def check_balances(self, expected: dict[str, int]) -> None:
        with self.w.pool.connection() as conn:
            rows = conn.execute("SELECT id, balance FROM ledger_account WHERE balance <> 0").fetchall()
        actual = {self.names.get(a, f"?{a}"): int(b) for a, b in rows}
        assert actual == expected

    def check_reserve(self, expected: dict[str, Any]) -> None:
        assert self.onchain == expected["on_chain"], "the simulated chain follows the vector"
        with self.w.pool.connection() as conn:
            totals = ledger_totals(conn)
            q20 = mirror_at(conn, 10**12)
        liab = expected["liabilities_and_operator_funds"]
        assert totals.mirror == expected["mirror"] == q20
        assert {
            "members": totals.members,
            "escrow": totals.escrow,
            "pending_withdrawal": totals.pending_withdrawal,
            "suspense_deposit": totals.suspense_deposit,
            "operator_fees": totals.operator_fees,
            "operator_equity": totals.operator_equity + totals.grant_budget + totals.unclaimed,
        } == liab
        assert totals.liabilities_and_operator_funds == totals.mirror  # ACC-1: double entry
        if expected["reconciliation"] == "PASS":
            assert sum(self.onchain.values()) == totals.mirror  # ACC-20 holds at this cut
        else:  # the ledger alone never shows the mismatch: it is internally balanced either way
            assert sum(self.onchain.values()) != totals.mirror or expected["unprocessed_txs"] > 0

    def check_state(self, state: dict[str, Any]) -> None:  # noqa: PLR0912 - one branch per state key
        for k, v in state.items():
            if k == "deposit":
                assert self.scalar("SELECT status FROM deposit WHERE id = %s", (self.last_deposit,)) == v
            elif k.startswith("tx-"):
                assert self.scalar("SELECT status FROM deposit WHERE id = %s", (self.deposits[k],)) == v
            elif k == "withdrawal":
                assert self.current_w is not None
                assert self.scalar("SELECT status FROM withdrawal WHERE id = %s", (self.current_w.id,)) == v
            elif k == "fee_waived":
                assert self.current_w is not None and self.current_w.fee_waived is v
            elif k == "obligation_cancel_state":
                assert self.scalar("SELECT cancel_state FROM chain_obligation WHERE id = %s", (self.current_ob,)) == v
            elif k == "obligation_exec_state":
                assert self.scalar("SELECT obligation_exec_state_of(%s)", (self.current_ob,)) == v
            elif k == "obligation":
                assert self.scalar("SELECT key FROM chain_obligation WHERE id = %s", (self.current_ob,)).startswith(
                    "obligation:" + v.split(":")[1]
                )
            elif k == "intent":
                assert self.scalar("SELECT status FROM chain_intent WHERE obligation_id = %s", (self.current_ob,)) == v
            elif k.startswith("grant:"):
                assert self.scalar("SELECT status FROM welcome_grant WHERE user_id = %s", (self.user(k[6:]),)) == v
            elif k == "grants_today":
                assert (
                    self.scalar(
                        """SELECT count(*) FROM welcome_grant WHERE status = 'CREDITED'
                        AND (credited_at AT TIME ZONE 'UTC')::date = (yb_now() AT TIME ZONE 'UTC')::date"""
                    )
                    == v
                )
            elif k.startswith("inviter:"):
                assert (
                    self.scalar(
                        "SELECT count(*) FROM welcome_grant WHERE status = 'CREDITED' AND inviter_user_id = %s",
                        (self.user(k[8:]),),
                    )
                    == v
                )
            elif k in ("withdrawals_frozen", "settlement_frozen", "exposure_frozen"):
                assert bool(self.scalar("SELECT coalesce(bool_or(active), false) FROM system_flag WHERE name = %s",
                                        (k,))) is v  # fmt: skip
            elif k == "challenge":
                assert self.scalar("SELECT status FROM challenge ORDER BY created_at DESC LIMIT 1") == v
            elif k == "a_matched":
                assert self.scalar("SELECT a_matched FROM challenge ORDER BY created_at DESC LIMIT 1") == v
            elif k == "settlement":
                assert self.scalar("SELECT settlement_kind FROM settlement ORDER BY t DESC LIMIT 1") == v
            elif k == "residual":
                assert self.scalar("SELECT residual FROM settlement ORDER BY t DESC LIMIT 1") == v
            elif k == "deletion_request":
                assert self.scalar("SELECT phase FROM deletion_request WHERE user_id = %s", (self.user("dave"),)) == v
            elif k == "remainder_handling":
                assert self.scalar("SELECT remainder_handling FROM deletion_request WHERE user_id = %s",
                                   (self.user("dave"),)) == v  # fmt: skip
            elif k.startswith("user:"):
                assert self.scalar("SELECT status FROM app_user WHERE id = %s", (self.user(k[5:]),)) == v
            elif k == "member_liabilities":
                with self.w.pool.connection() as conn:
                    assert ledger_totals(conn).member_liabilities == v
            elif k == "correction":
                assert self.scalar("SELECT count(*) FROM correction WHERE id = %s", (UUID(self.sym[v]),)) == 1
            elif k == "community_attribution":
                for acc, community in v.items():
                    kind_, sym = acc.split(":")
                    item = self.markets[sym] if kind_ == "market" else self.challenges[sym]
                    assert self.scalar("SELECT community_id FROM ledger_account WHERE market_id = %s OR challenge_id = %s",
                                       (item, item)) == self.communities[community]  # fmt: skip
            # other keys describe gateway internals (nonce, attempt numbers, alerts, cut) that the hooks set up

    # --- driver -------------------------------------------------------------------------------------------------

    def run(self) -> None:
        with self.w.tx() as tx:
            grants.publish_grant_policy(tx, created_by_user_id=self.w.operator)
        start = HOOKS.get((self.cid, -1))
        if start is not None:
            start(self)
        for i, step in enumerate(self.case["steps"]):
            self.flush_deferred()
            pre = HOOKS.get((self.cid, i, "pre"))
            if pre is not None:
                pre(self)
            for ev in step["chain"]:
                self.chain_event(ev)
            self.apply(step["postings"])
            post_hook = HOOKS.get((self.cid, i, "post"))
            if post_hook is not None:
                post_hook(self)
            for r in step["rejected"]:
                self.reject(r)
            self.check_state(step["state"])
            self.check_balances(step["balances_after"])
            self.check_reserve(step["reserve_after"])
        self.flush_deferred()


# --- per-case lifecycle hooks (streams B and C in production) ----------------------------------------------------


def _approve_and_sign(r: Replay, fee: int) -> None:
    assert r.current_w is not None
    r.approve(r.current_w, sign_fee=fee)


def _led03_return(r: Replay) -> None:
    oid = r.return_obligation("tx-s2")
    r.awaiting[("hot", "unknown-wallet")] = r.w.chain.sign(oid, fee=f.MIN_FEE)


def _led10_cooling_off(r: Replay) -> None:
    assert r.current_w is not None
    with r.w.tx() as tx:
        tx.execute(
            "UPDATE withdrawal SET status = 'COOLING_OFF', cooling_off_until = yb_now() + interval '24 hours' WHERE id = %s",
            (r.current_w.id,),
        )


def _led11_unknown(r: Replay) -> None:
    assert r.current_w is not None
    att = r.approve(r.current_w, sign_fee=f.MIN_FEE)
    assert att is not None
    r.w.chain.set_intent(att.intent_id, "UNKNOWN")


def _led11_proof(r: Replay) -> None:
    assert r.current_w is not None
    r.w.chain.prove_not_executed(r.current_w.attempts[-1])


def _led11_resign(r: Replay) -> None:
    assert r.current_w is not None
    r.sign(r.current_w, f.MIN_FEE)


def _led13_topup(r: Replay) -> None:
    r.transfer_obligation("anchor-1", "hot", "anchor", 1_000_000, "TOP_UP_ANCHOR", f.MIN_FEE + f.ACCOUNT_CREATION_FEE)


def _led13_anchor(r: Replay) -> None:
    period = date(2027, 1, 15)
    with r.w.tx() as tx:
        aid = fx.log_anchor(tx, period.isoformat())
        oid = fx.obligation(tx, kind="ANCHOR", key=naming.anchor_obligation(period), sender=r.w.reserve.anchor,
                            recipient=None, amount=1, max_fee=f.MIN_FEE, anchor_id=aid)  # fmt: skip
    r.obligations[period.isoformat()] = oid
    r.current_ob = oid
    r.awaiting[("anchor", None)] = r.w.chain.sign(oid, fee=f.MIN_FEE)


def _led16_detected(r: Replay) -> None:
    with r.w.pool.connection() as conn:
        assert "ACC-18" in violations(conn, ["ACC-18"]), "a foreign transaction from R is an ACC-18 violation"
    r.raise_reserve_freezes()


def _led16_resolved(r: Replay) -> None:
    with r.w.pool.connection() as conn:
        assert violations(conn, ["ACC-18"]) == {}
    r.lift_freezes()


def _led17_closing(r: Replay) -> None:
    with r.w.tx() as tx:
        fx.deletion_request(tx, r.user("dave"))


def _led17_forfeit(r: Replay) -> None:
    with r.w.tx() as tx:
        fx.start_forfeit_grace(tx, r.user("dave"))


def _led17_executed(r: Replay) -> None:
    with r.w.tx() as tx:
        tx.execute(
            """UPDATE app_user SET status = 'DELETED', erased_at = yb_now(), email = NULL, display_name = NULL
                WHERE id = %s""",
            (r.user("dave"),),
        )
        tx.execute("UPDATE deletion_request SET executed_at = yb_now() WHERE user_id = %s", (r.user("dave"),))


def _led20_approved(r: Replay) -> None:
    assert r.current_w is not None
    r.approve(r.current_w, sign_fee=None)  # state APPROVED, obligation NEVER_SIGNED


def _led21_unknown(r: Replay) -> None:
    _led11_unknown(r)


def _led21_staff_reject(r: Replay) -> None:
    w = r.current_w
    assert w is not None and w.obligation_id is not None
    r.request_cancel(w.obligation_id, "STAFF_REJECTED", w)


def _led21_proof(r: Replay) -> None:
    w = r.current_w
    assert w is not None and w.obligation_id is not None
    r.complete_cancel(w.obligation_id, w.attempts[-1])


def _led22_member_cancel(r: Replay) -> None:
    w = r.current_w
    assert w is not None and w.obligation_id is not None
    r.request_cancel(w.obligation_id, "MEMBER_CANCELLED", w)


def _led23_sweep(r: Replay) -> None:
    r.transfer_obligation("sweep-1", "hot", "cold", 400_000_000, "SWEEP_TO_COLD", f.MIN_FEE + f.ACCOUNT_CREATION_FEE)


def _led23_topup(r: Replay) -> None:
    r.transfer_obligation("topup-1", "cold", "hot", 100_000_000, "TOP_UP_HOT", f.MIN_FEE)


def _led23_cancelled_sweep(r: Replay) -> None:
    att = r.transfer_obligation("sweep-2", "hot", "cold", 50_000_000, "SWEEP_TO_COLD", f.MIN_FEE)
    assert att is not None
    r.awaiting.pop(("hot", "cold"))
    oid = r.obligations["sweep-2"]
    r.request_cancel(oid, "STAFF_CANCELLED")
    r.complete_cancel(oid, att)


def _led24_return_then_claim(r: Replay) -> None:
    oid = r.return_obligation("tx-s4")
    att = r.w.chain.sign(oid, fee=f.MIN_FEE)
    r.awaiting[("hot", "unknown-wallet")] = att
    r.request_cancel(oid, "STAFF_CANCELLED")


def _led24_proof(r: Replay) -> None:
    oid = r.obligations["tx-s4"]
    r.complete_cancel(oid, r.awaiting.pop(("hot", "unknown-wallet")))


def _led25_signed_twice(r: Replay) -> None:
    w = r.current_w
    assert w is not None
    first = r.approve(w, sign_fee=f.MIN_FEE + f.ACCOUNT_CREATION_FEE)
    assert first is not None
    r.w.chain.prove_not_executed(first)
    r.sign(w, f.MIN_FEE)


def _led26_noon(r: Replay) -> None:
    r.w.db.set_clock_offset(fx.noon_utc_offset())


def _led26_next_day(r: Replay) -> None:
    r.w.db.set_clock_offset(fx.noon_utc_offset(days=1))


HOOKS: dict[tuple[Any, ...], Callable[[Replay], None]] = {
    ("LED-03", 1, "pre"): _led03_return,
    ("LED-06", 2, "pre"): lambda r: _approve_and_sign(r, 1_000),
    ("LED-07", 2, "pre"): lambda r: _approve_and_sign(r, 1_001_000),
    ("LED-08", 2, "pre"): lambda r: _approve_and_sign(r, 1_000),
    ("LED-09", 2, "pre"): lambda r: _approve_and_sign(r, 1_000),
    ("LED-10", 0, "post"): _led10_cooling_off,
    ("LED-11", 1, "pre"): _led11_unknown,
    ("LED-11", 2, "pre"): _led11_proof,
    ("LED-11", 3, "pre"): _led11_resign,
    ("LED-13", 1, "pre"): _led13_topup,
    ("LED-13", 2, "pre"): _led13_anchor,
    ("LED-16", 1, "post"): _led16_detected,
    ("LED-16", 2, "post"): _led16_resolved,
    ("LED-17", 1, "pre"): _led17_closing,
    ("LED-17", 4, "pre"): lambda r: _approve_and_sign(r, 1_001_000),
    ("LED-17", 8, "pre"): _led17_forfeit,
    ("LED-17", 9, "pre"): _led17_executed,
    ("LED-20", 0, "post"): _led20_approved,
    ("LED-21", 0, "post"): _led21_unknown,
    ("LED-21", 1, "pre"): _led21_staff_reject,
    ("LED-21", 3, "pre"): _led21_proof,
    ("LED-22", 0, "post"): lambda r: _approve_and_sign(r, 1_000),
    ("LED-22", 1, "pre"): _led22_member_cancel,
    ("LED-23", 1, "pre"): _led23_sweep,
    ("LED-23", 2, "pre"): _led23_topup,
    ("LED-23", 3, "pre"): _led23_cancelled_sweep,
    ("LED-24", 1, "pre"): _led24_return_then_claim,
    ("LED-24", 2, "pre"): _led24_proof,
    ("LED-25", 1, "post"): _led25_signed_twice,
    ("LED-25", 7, "post"): lambda r: r.raise_reserve_freezes(),
    ("LED-25", 8, "post"): lambda r: r.lift_freezes(),
    ("LED-26", -1): _led26_noon,
    ("LED-26", 2, "pre"): _led26_next_day,
}


@pytest.mark.parametrize("case_id", sorted(CASES))
def test_ledger_flow_vector(world: World, case_id: str) -> None:
    replay = Replay(world, CASES[case_id])
    replay.run()
    expected_postings = sum(len(s["postings"]) for s in CASES[case_id]["steps"])
    assert replay.checked_postings == expected_postings
    assert replay.checked_rejections >= sum(len(s["rejected"]) for s in CASES[case_id]["steps"])
    # the full job on the final state: the cursor past the last block, every invariant holds
    world.chain.set_cursor(world.chain.heights + 2)
    report = run_invariant_check(world.pool, strict_lock_order=True, full=True)
    assert report.ok, [f.as_json() for f in report.failures]


def test_every_vector_case_is_replayed() -> None:
    assert sorted(CASES) == [f"LED-{n:02d}" for n in range(1, 27)]
    kinds = {p["kind"] for c in CASES.values() for s in c["steps"] for p in s["postings"]}
    # ISSUANCE_FUNDING (revision 0012) exists only in STANDALONE: tests/standalone/test_issuance.py
    assert kinds == {k.value for k in PostingKind} - {"UNCLAIMED_CLAIM", "OPERATOR_TRANSFER", "ISSUANCE_FUNDING"}
