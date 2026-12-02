"""Escrow reservation and release primitives for markets and challenges (accounting §4.2, §6; P4–P9).

The ledger halves of the market and challenge flows. The flows themselves (state machines §3–§7: who may stake,
item locks, status transitions, settlement rows, ``settle()``) arrive with markets and challenges; these functions
run inside such a transaction, after the item lock, and post exactly one effect each:

=====================  ===================================  ==============================  =======================
function               posting                              key                             refused while
=====================  ===================================  ==============================  =======================
:func:`stake`          ``STAKE`` member → market escrow     ``stake:{prediction_id}``       ``exposure_frozen``
:func:`challenge_lock` ``CHALLENGE_LOCK`` proposer → escrow ``challenge:{id}:lock``         ``exposure_frozen``
:func:`challenge_accept`  ``CHALLENGE_ACCEPT`` (+ release)  ``…:accept`` (+ ``…:release``)  ``exposure_frozen``
:func:`challenge_release` ``CHALLENGE_RELEASE`` escrow → p  ``challenge:{id}:release``      — (continues, §9.5)
:func:`settle_escrow`  ``SETTLEMENT`` / ``REFUND``          ``settle:{m}`` / ``…:settle``   ``settlement_frozen``
=====================  ===================================  ==============================  =======================

Every function locks all accounts of its transaction with one ``lock_accounts`` call (state machines §8.1 step 4),
checks the debited balance after the lock (``INSUFFICIENT_BALANCE``; the balance CHECK is the backstop — one
global member balance backs every community, so a second stake fails when the first used the YAP: LED-15,
T-CONC-11) and lets ``posting_check`` verify the shape, the community attribution and own accounts at commit.
"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.errors import InsufficientBalance, PostingInvalid
from yapbet.freeze.flags import Operation
from yapbet.ledger import naming
from yapbet.ledger._support import account, refuse_if_frozen, require_amount
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.posting import Entry, LockedAccount, PostingResult, create_account, lock_accounts, post


def open_market_escrow(tx: Tx, market_id: UUID, community_id: UUID) -> UUID:
    """The ``MARKET_ESCROW`` account of a market (created with the market, balance 0)."""
    return create_account(tx, AccountKind.MARKET_ESCROW, market_id, community_id=community_id)


def open_challenge_escrow(tx: Tx, challenge_id: UUID, community_id: UUID) -> UUID:
    """The ``CHALLENGE_ESCROW`` account of a challenge (created with the challenge, balance 0)."""
    return create_account(tx, AccountKind.CHALLENGE_ESCROW, challenge_id, community_id=community_id)


def _posted(tx: Tx, key: str) -> bool:
    return tx.execute("SELECT 1 FROM posting WHERE idempotency_key = %s", (key,)).fetchone() is not None


def _require_balance(tx: Tx, locked: Mapping[UUID, LockedAccount], debit: UUID, amount: int, keys: list[str]) -> None:
    if locked[debit].balance < amount and not all(_posted(tx, k) for k in keys):
        raise InsufficientBalance(f"available {locked[debit].balance} yip < {amount} yip")


def stake(
    tx: Tx, *, market_id: UUID, community_id: UUID, user_id: UUID, prediction_id: UUID, amount: int
) -> PostingResult:
    """P4: the member's stake moves from available to the market escrow (the ``prediction`` row exists)."""
    require_amount(amount)
    refuse_if_frozen(tx, Operation.STAKE)
    member, escrow = account(tx, AccountKind.MEMBER, user_id), account(tx, AccountKind.MARKET_ESCROW, market_id)
    key = naming.stake(prediction_id)
    locked = lock_accounts(tx, (member, escrow))
    _require_balance(tx, locked, member, amount, [key])
    return post(
        tx,
        PostingKind.STAKE,
        key,
        [Entry(member, -amount), Entry(escrow, amount)],
        community_id=community_id,
        market_id=market_id,
        prediction_id=prediction_id,
        user_id=user_id,
    )


def challenge_lock(tx: Tx, *, challenge_id: UUID, community_id: UUID, proposer_id: UUID, a: int) -> PostingResult:
    """P5 (H1): the proposer's ``a`` is locked in the challenge escrow."""
    require_amount(a)
    refuse_if_frozen(tx, Operation.CHALLENGE_LOCK)
    member = account(tx, AccountKind.MEMBER, proposer_id)
    escrow = account(tx, AccountKind.CHALLENGE_ESCROW, challenge_id)
    key = naming.challenge(challenge_id, "lock")
    locked = lock_accounts(tx, (member, escrow))
    _require_balance(tx, locked, member, a, [key])
    return post(
        tx,
        PostingKind.CHALLENGE_LOCK,
        key,
        [Entry(member, -a), Entry(escrow, a)],
        community_id=community_id,
        challenge_id=challenge_id,
        user_id=proposer_id,
    )


def challenge_accept(
    tx: Tx,
    *,
    challenge_id: UUID,
    community_id: UUID,
    opponent_id: UUID,
    proposer_id: UUID,
    f: int,
    release: int,
) -> tuple[PostingResult, PostingResult | None]:
    """P6 (H2): the opponent's ``F`` into the escrow, then the proposer's unmatched ``a − A`` back (if > 0) — two
    postings, one ``lock_accounts`` call over the union of their accounts."""
    require_amount(f)
    if release < 0:
        raise PostingInvalid("a release is ≥ 0")
    refuse_if_frozen(tx, Operation.CHALLENGE_ACCEPT)
    opponent, proposer = account(tx, AccountKind.MEMBER, opponent_id), account(tx, AccountKind.MEMBER, proposer_id)
    escrow = account(tx, AccountKind.CHALLENGE_ESCROW, challenge_id)
    accept_key, release_key = naming.challenge(challenge_id, "accept"), naming.challenge(challenge_id, "release")
    locked = lock_accounts(tx, (opponent, proposer, escrow))
    _require_balance(tx, locked, opponent, f, [accept_key])
    accepted = post(
        tx,
        PostingKind.CHALLENGE_ACCEPT,
        accept_key,
        [Entry(opponent, -f), Entry(escrow, f)],
        community_id=community_id,
        challenge_id=challenge_id,
        user_id=opponent_id,
    )
    released = None
    if release > 0:
        released = post(
            tx,
            PostingKind.CHALLENGE_RELEASE,
            release_key,
            [Entry(escrow, -release), Entry(proposer, release)],
            community_id=community_id,
            challenge_id=challenge_id,
            user_id=proposer_id,
        )
    return accepted, released


def challenge_release(
    tx: Tx, *, challenge_id: UUID, community_id: UUID, proposer_id: UUID, amount: int
) -> PostingResult:
    """H3/H4/H5 (decline, withdraw, expire): the proposer's ``a`` back. Continues during freezes (§9.5)."""
    require_amount(amount)
    proposer = account(tx, AccountKind.MEMBER, proposer_id)
    escrow = account(tx, AccountKind.CHALLENGE_ESCROW, challenge_id)
    lock_accounts(tx, (proposer, escrow))
    return post(
        tx,
        PostingKind.CHALLENGE_RELEASE,
        naming.challenge(challenge_id, "release"),
        [Entry(escrow, -amount), Entry(proposer, amount)],
        community_id=community_id,
        challenge_id=challenge_id,
        user_id=proposer_id,
    )


def settle_escrow(
    tx: Tx,
    kind: PostingKind,
    *,
    community_id: UUID,
    payouts: Mapping[UUID, int],
    market_id: UUID | None = None,
    challenge_id: UUID | None = None,
) -> PostingResult:
    """P7–P9: empty the escrow into the members' accounts in one posting (``SETTLEMENT`` or ``REFUND``).

    ``payouts`` maps user → amount (members with 0 get no entry); their sum must equal the escrow balance under the
    lock — a settlement always pays the whole escrow (ACC-6, ACC-8). The amounts come from ``settle()`` (later
    milestones); this primitive only moves them."""
    kind = PostingKind(kind)
    if kind not in (PostingKind.SETTLEMENT, PostingKind.REFUND) or (market_id is None) == (challenge_id is None):
        raise PostingInvalid("a settlement or refund of exactly one market or challenge")
    refuse_if_frozen(tx, Operation.SETTLEMENT if kind is PostingKind.SETTLEMENT else Operation.REFUND)
    if market_id is not None:
        escrow, key = account(tx, AccountKind.MARKET_ESCROW, market_id), naming.settle_market(market_id)
    else:
        assert challenge_id is not None
        escrow, key = account(tx, AccountKind.CHALLENGE_ESCROW, challenge_id), naming.challenge(challenge_id, "settle")
    paid = {u: require_amount(a) for u, a in payouts.items() if a != 0}
    members = {u: account(tx, AccountKind.MEMBER, u) for u in paid}
    locked = lock_accounts(tx, [escrow, *members.values()])
    total = sum(paid.values())
    if locked[escrow].balance != total and not _posted(tx, key):
        raise PostingInvalid(f"payouts {total} yip differ from the escrow balance {locked[escrow].balance} yip")
    return post(
        tx,
        kind,
        key,
        [Entry(escrow, -total), *(Entry(members[u], a) for u, a in paid.items())],
        community_id=community_id,
        market_id=market_id,
        challenge_id=challenge_id,
    )
