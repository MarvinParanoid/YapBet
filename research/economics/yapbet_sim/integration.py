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
