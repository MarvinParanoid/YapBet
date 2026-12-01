"""Chain cost of one market under each integration option (M0.2 does not select one).

    I0  off-chain points: no YAP, no chain transactions.
    I1  every stake is a user-signed Transfer to an operator escrow; every payout/refund a Transfer back.
    I2  reserve-backed internal ledger: stakes and payouts are ledger postings; the chain sees deposits,
        withdrawals and (optional) anchors.
    I4  wallet-native with simplified onboarding: as I1 (user-signed stakes, escrow payouts), but the app
        creates and funds a wallet for every new member. YapChain v2 has no fee sponsorship: the sender of a
        transfer always pays its fee (protocol.md §6.5), so every member needs an on-chain balance.

Escrow layout for I1/I4: "shared" (one escrow address, one nonce queue) or "per_market" (a new address per
market; the first transfer into it must carry the 1 YAP creation surcharge, and the operator must pre-fund
the payout fees).
"""

from __future__ import annotations

from .chain import TESTNET2, ChainParams

ARCHS = ("I0", "I1_shared", "I1_per_market", "I2", "I4_shared")


def market_cost(rec: dict, arch: str, markets_per_user_season: int = 20, anchors: int = 2,
                p: ChainParams = TESTNET2) -> dict:
    """Per-market chain cost in yip, split by payer. `rec` is a runner record."""
    f, c = p.min_fee, p.account_creation_fee
    stakers, tx_in, tx_out = rec["stakers"], rec["tx_in"], rec["tx_out"]
    user = op = burned_creation = txs = 0
    if arch == "I0":
        pass
    elif arch in ("I1_shared", "I4_shared", "I1_per_market"):
        user += tx_in * f
        op += tx_out * f
        txs += tx_in + tx_out
        if arch == "I1_per_market" and tx_in:
            op += c + f                      # operator creates the escrow (1 yip + surcharge) and
            burned_creation += c             # pre-funds payout fees in the same transfer
            txs += 1
    elif arch == "I2":
        op += anchors * (f + 1)              # Burn{1 yip} with memo per anchor
        txs += anchors
        # deposits (user pays) and withdrawals (operator pays) amortised over a season's markets
        user += stakers * f / markets_per_user_season
        op += stakers * f / markets_per_user_season
        txs += 2 * stakers / markets_per_user_season
    else:
        raise ValueError(arch)
    return {"user_yip": user, "operator_yip": op, "creation_burn_yip": burned_creation, "txs": txs}


def onboarding_cost(arch: str, p: ChainParams = TESTNET2) -> dict:
    """One-off chain cost per new member (yip), and who must bear it."""
    f, c = p.min_fee, p.account_creation_fee
    return {
        "I0": {"yip": 0, "note": "points only"},
        "I1_shared": {"yip": f + c, "note": "member must already hold YAP; first funding of a new address"},
        "I1_per_market": {"yip": f + c, "note": "as I1"},
        "I2": {"yip": 0, "note": "allowance credited in the ledger; 1 YAP + fee only on a first withdrawal "
                                 "to a new address"},
        "I4_shared": {"yip": f + c, "note": "mandatory: the app funds every new wallet (no fee sponsorship)"},
    }[arch]


# ---------------------------------------------------------------------------------------------------------
# Fee accounting for on-chain settlement (I1, I4) and withdrawals (I2). No fee sponsorship exists (C14): the
# sender of every transfer pays its fee, so escrow/reserve payouts are paid by the escrow/reserve address.
#
# Escrow balance identity (per escrow address):
#     onchain_balance = sum(open stakes) + sum(owed, not yet sent) + fee_float
# Collateral (stakes and owed payouts) is never used for fees; fees come only from `fee_float` (policy
# "operator_pays") or are deducted from the recipient's own payout ("recipient_pays").
# ---------------------------------------------------------------------------------------------------------


def plan_onchain_payouts(owed: dict[str, int], carried: dict[str, int], exists: set[str], fee_float: int,
                         min_onchain_payout: int, policy: str = "operator_pays",
                         p: ChainParams = TESTNET2) -> dict:
    """Plan payout/refund transfers from an escrow.

    owed:     newly settled amounts per recipient (gross, exact pool math)
    carried:  amounts owed from earlier settlements that were too small to send (dust)
    Returns transfers [(recipient, amount_sent, fee)], new carried, fee_float after, and stalled recipients.
    A recipient's total (carried + owed) is sent only if, after fees under the policy, at least
    `min_onchain_payout` arrives; otherwise it stays owed (a ledger liability backed by the escrow)."""
    if policy not in ("operator_pays", "recipient_pays"):
        raise ValueError(policy)
    before = sum(owed.values()) + sum(carried.values()) + fee_float
    new_carried = dict(carried)
    for r, v in owed.items():
        new_carried[r] = new_carried.get(r, 0) + v
    transfers, stalled = [], []
    for r in sorted(new_carried):
        total = new_carried[r]
        fee = p.min_fee + (0 if r in exists else p.account_creation_fee)
        send = total if policy == "operator_pays" else total - fee
        if send < max(1, min_onchain_payout):
            continue                                       # stays owed (dust); never sent at a loss
        if policy == "operator_pays":
            if fee_float < fee:
                stalled.append(r)                          # escrow cannot pay the fee: stop, do not dip
                continue                                   # into collateral
            fee_float -= fee
        transfers.append((r, send, fee))
        del new_carried[r]
    after = sum(a + f for _, a, f in transfers) + sum(new_carried.values()) + fee_float
    assert before == after, (before, after)
    return {"transfers": transfers, "carried": new_carried, "fee_float": fee_float, "stalled": stalled}


def plan_withdrawal(amount: int, recipient_exists: bool, policy: str = "recipient_pays",
                    p: ChainParams = TESTNET2) -> dict:
    """I2 withdrawal of `amount` from a member's ledger balance. Under "recipient_pays" the transfer fee (and
    the creation surcharge for a never-funded address) is deducted; the member's balance falls by `amount`
    and the reserve's on-chain balance falls by `amount` exactly."""
    fee = p.min_fee + (0 if recipient_exists else p.account_creation_fee)
    if policy == "recipient_pays":
        net = amount - fee
        if net < 1:
            return {"ok": False, "reason": "AMOUNT_BELOW_FEE", "minimum": fee + 1}
        return {"ok": True, "sent": net, "fee": fee, "ledger_debit": amount, "reserve_debit": amount}
    return {"ok": True, "sent": amount, "fee": fee, "ledger_debit": amount, "operator_float_debit": fee,
            "reserve_debit": amount + fee}
