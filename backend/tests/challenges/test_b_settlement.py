# ruff: noqa: F811
"""M1.7 stream B: receipts of the time-driven and terminal paths (contracts §7.2, O1), the settlement view and the
D90 commitments of every settled path recomputed with ``libs/canonical``, and receipt visibility (PRV-T3). Expected
figures are computed in the tests (CH-E02: a = 1 000 000, c = 600 000, F = 250 000 → A = 416 666)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.challenges.b_support import (
    accepted,
    bw,  # noqa: F401 - the fixture
    cancel_consent,
    closed,
    ledger,
    log_entries,
    matched,
    receipt_source,
    receipts_of,
    verified,
)
from tests.challenges.support import (
    create,
    disagree_stand_in,
    pair,
    propose,
    settled_row,
    verify_commitments,
)
from tests.markets.world import DAY, YAP, World
from yapbet.challenges import core, receipts, settlement_views

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
A_M = matched(A, C, F)  # 416 666 — recomputed here
assert A_M == 416_666


def _by_source(w: World, chid: str) -> dict[tuple[UUID, UUID], dict[str, Any]]:
    return {(r["user_id"], r["source_id"]): r for r in receipts_of(w, chid)}


def test_h5_expiry_issues_the_proposers_release_receipt(bw: World) -> None:
    w = bw
    p = pair(w)
    chid = str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])
    w.advance_clock(3600 + 1)
    assert w.run_worker() == 1
    rs = _by_source(w, chid)
    released = rs[(p.proposer.user_id, receipt_source(chid, "released"))]
    assert (p.opponent.user_id, receipt_source(chid, "released")) not in rs  # only the party whose YAP moved
    expired = w.rows("SELECT idx FROM log_entry WHERE entry_type = 'CHALLENGE_EXPIRED'")[0][0]
    assert int(released["record"]["log_entry"]["index"]) == expired
    verified(w, p.proposer, released["id"], p.cid, chid)
    assert w.run_worker() == 0 and len(receipts_of(w, chid)) == 2  # created + released; a rerun adds nothing


def test_h9_h11_h15_settle_with_both_parties_receipts_and_recomputable_commitments(bw: World) -> None:
    w = bw
    p = pair(w)
    # H9 — nobody proposes: deciding entry CHALLENGE_CLOSED
    h9 = closed(p, a=A, c=C, f=F)
    # H11 — a proposal nobody answers: deciding entry CHALLENGE_OUTCOME_PROPOSED
    h11 = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, h11.chid, "NO").status_code == 200
    # H15 — a disagreement nobody resolves (stand-in for stream C's H12): deciding entry CHALLENGE_DISPUTED
    h15 = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, h15.chid, "YES").status_code == 200
    dispute = disagree_stand_in(p, h15.chid, disputer=p.opponent, decider=p.third)
    w.advance_clock(14 * DAY + 3 * DAY)
    assert w.run_worker() == 3
    assert w.run_worker() == 0  # a duplicate run changes nothing
    expected = {
        h9.chid: (("CHALLENGE_CLOSED", UUID(h9.chid)), "NONE", "RESOLVER_UNAVAILABLE", "REFUND", A_M, F),
        h11.chid: (
            ("CHALLENGE_OUTCOME_PROPOSED", w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", h11.chid)),
            "PARTIES",
            None,
            "SETTLEMENT",
            0,
            A_M + F,  # proposer_side YES, outcome NO: the opponent takes the whole pot
        ),
        h15.chid: (("CHALLENGE_DISPUTED", dispute), "NONE", "CHALLENGE_NO_AGREEMENT", "REFUND", A_M, F),
    }
    for chid, (deciding, decided_by, void_cause, kind, pay_p, pay_o) in expected.items():
        posting = ledger(w, chid)[-1]
        names = {"Bob": pay_p, "Carol": pay_o}
        assert posting == (kind, {"escrow": -(A_M + F), **{n: v for n, v in names.items() if v}}), chid
        settled = verify_commitments(w, p.cid, chid, deciding[0], deciding[1])
        assert (settled["decided_by"], settled["void_cause"], settled["decision"]) == (decided_by, void_cause, None)
        assert (settled["payout_proposer"], settled["payout_opponent"]) == (str(pay_p), str(pay_o))
        row = settled_row(w, chid)
        assert row["total"] == A_M + F and row["scored"] is False
        # the settlement view's proof carries the same facts a verifier recomputes
        with w.tx() as tx:
            ch = core.get(tx, UUID(chid))
            assert ch is not None
            proof = settlement_views.proof(tx, ch)
        assert proof["decided_by"] == decided_by and proof["deciding_entry"] == deciding[0]
        assert (proof["input_commitment"], proof["output_commitment"]) == (row["input"], row["output"])
        # O1: both parties receive a settlement receipt of their own, at the CHALLENGE_SETTLED entry
        rs = _by_source(w, chid)
        settled_idx = w.rows(
            "SELECT idx FROM log_entry WHERE entry_type = 'CHALLENGE_SETTLED' AND source_id = %s", UUID(chid)
        )[0][0]
        mine = {u: rs[(u, receipt_source(chid, "settled"))] for u in (p.proposer.user_id, p.opponent.user_id)}
        assert {int(r["record"]["log_entry"]["index"]) for r in mine.values()} == {settled_idx}
        for user, member in ((p.proposer.user_id, p.proposer), (p.opponent.user_id, p.opponent)):
            verified(w, member, mine[user]["id"], p.cid, chid)
            assert mine[user]["record"]["party_probability"] is None and mine[user]["record"]["leaf"] is None
        assert len([r for r in receipts_of(w, chid) if r["source_id"] == receipt_source(chid, "settled")]) == 2
    assert w.balance(p.proposer) + w.balance(p.opponent) == 200 * YAP  # nothing created, nothing lost


def test_settlement_view_is_the_openapi_shape_and_a_cancel_has_none(bw: World) -> None:
    w = bw
    p = pair(w)
    cancelled = accepted(p, a=100_000, c=70_000, f=40_000)
    assert cancel_consent(p.proposer, cancelled.chid).status_code == 200
    assert cancel_consent(p.opponent, cancelled.chid).status_code == 200
    s = closed(p, a=A, c=C, f=F)
    w.advance_clock(14 * DAY)
    assert w.run_worker() == 1
    got = (
        w.second_client(p.third).get(f"/api/v1/challenges/{s.chid}/settlement").json()["data"]
    )  # visible to the community (REQ-H6)
    with w.tx() as tx:
        ch = core.get(tx, UUID(s.chid))
        assert ch is not None
        assert settlement_views.settlement_view(tx, w.ctx, ch, p.third.user_id) == got
    assert got["state"] == "SETTLED" and got["summary"]["void_cause"] == "RESOLVER_UNAVAILABLE"
    assert [(ln["staked"], ln["payout"], ln["net"], ln["outcome"], ln["scored"]) for ln in got["lines"]] == [
        (str(A_M), str(A_M), "0", "REFUNDED", False),
        (str(F), str(F), "0", "REFUNDED", False),
    ]
    assert got["log_index"] == w.rows("SELECT idx FROM log_entry WHERE entry_type = 'CHALLENGE_SETTLED'")[0][0]
    with w.tx() as tx:
        ch = core.get(tx, UUID(cancelled.chid))
        assert ch is not None
        assert settlement_views.settlement_view(tx, w.ctx, ch, p.proposer.user_id) == {
            "state": "NOT_SETTLED",
            "item_status": "CANCELLED_MUTUAL",
        }


def test_receipts_are_visible_to_their_owner_only(bw: World) -> None:
    w = bw
    p = pair(w)
    s = accepted(p, a=100_000, c=70_000, f=40_000)
    assert cancel_consent(p.proposer, s.chid).status_code == 200
    assert cancel_consent(p.opponent, s.chid).status_code == 200
    rs = receipts_of(w, s.chid)
    settled = [r for r in rs if r["source_id"] == receipt_source(s.chid, "settled")]
    assert len(settled) == 2
    by_user = {r["user_id"]: r for r in settled}
    # the other party, a third member and the owner of the community never see them
    for reader in (p.third, p.owner):
        for r in settled:
            assert reader.get(f"/api/v1/receipts/{r['id']}").status_code == 404
    assert p.opponent.get(f"/api/v1/receipts/{by_user[p.proposer.user_id]['id']}").status_code == 404
    assert p.proposer.get(f"/api/v1/receipts/{by_user[p.opponent.user_id]['id']}").status_code == 404
    mine = p.proposer.get("/api/v1/users/me/receipts", challenge_id=s.chid).json()["data"]
    ids = {str(item["record"]["receipt_id"]) for item in mine}
    assert ids == {r["record"]["receipt_id"] for r in rs if r["user_id"] == p.proposer.user_id}
    assert not ids & {r["record"]["receipt_id"] for r in rs if r["user_id"] == p.opponent.user_id}
    # no text, reason or probability in any record
    for r in rs:
        assert set(r["record"]) == {
            "schema", "community_id", "receipt_id", "kind", "item_type", "item_id", "recipient", "issued_at",
            "leaf", "leaf_hash", "log_entry", "head", "party_probability",
        }  # fmt: skip
        assert r["record"]["party_probability"] is None and r["record"]["kind"] == "CHALLENGE"


def test_receipt_issuers_for_the_other_streams_are_idempotent_and_verify(bw: World) -> None:
    """The issuers streams A and C call (confirm, decide, a fact's id, a probability on the own receipt) — once per
    ``source_id``; a repeat issues nothing."""
    w = bw
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    resolution = uuid4()
    with w.tx() as tx:
        ch = core.get(tx, UUID(s.chid))
        assert ch is not None
        entry = core.append(
            tx, w.ctx, ch, "CHALLENGE_CLOSED", ch.id, {"challenge_id": s.chid}
        )  # existing entry, re-read
        t = core.action_time(tx, ch)
        receipts.issue_confirmed(tx, w.ctx, ch, p.opponent.user_id, entry, t)
        receipts.issue_confirmed(tx, w.ctx, ch, p.opponent.user_id, entry, t)
        receipts.issue_decided(tx, w.ctx, ch, p.third.user_id, entry, t)
        receipts.issue_fact(tx, w.ctx, ch, p.proposer.user_id, resolution, entry, t)
        receipts.issue(
            tx,
            w.ctx,
            ch,
            p.proposer.user_id,
            source_id=UUID(s.chid),
            entry=entry,
            t=t,
            party_probability={"num": 3, "den": 10},
        )
    rs = _by_source(w, s.chid)
    assert rs[(p.opponent.user_id, receipt_source(s.chid, "confirm"))]["record"]["party_probability"] is None
    assert (p.third.user_id, receipt_source(s.chid, "decide")) in rs and (p.proposer.user_id, resolution) in rs
    own = rs[(p.proposer.user_id, UUID(s.chid))]  # the creation receipt of M1.3 already exists: unchanged, not replaced
    assert own["record"]["party_probability"] is None
    assert len([r for r in receipts_of(w, s.chid) if r["source_id"] == receipt_source(s.chid, "confirm")]) == 1
    assert log_entries(w, s.chid, "CHALLENGE_CLOSED") != []
