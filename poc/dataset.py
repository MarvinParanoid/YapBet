"""EXPERIMENTAL (standalone migration PoC): the representative STANDALONE dataset, built through service code.

Money enters only through ``experimental_issue``; every other state comes from the API and the ledger services.
All member-actionable deadlines of the finished dataset are at least ``MIN_AHEAD`` seconds in the future, so a
migration window right after the build passes the deadline census (T1); experiment E10 adds a deadline inside it.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from poc.common import YAP, World, experimental_issue, f, standalone_world
from tests.challenges.test_f_challenges import accept as ch_accept
from tests.challenges.test_f_challenges import create as ch_create
from tests.challenges.test_f_challenges import propose as ch_propose
from tests.markets.test_f_market_flows import close, create_market, predict, propose
from tests.markets.world import Member, market_body
from yapbet.ledger import grants, operator, unclaimed
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.corrections import create_correction

HOURS = 3600
U = YAP // 10  # the PoC scale: every amount is one tenth of a YAP-sized figure, so a real funding costs ~100 YAP


def build(cluster: Any, dbname: str) -> dict[str, Any]:
    w = standalone_world(cluster, dbname)
    info: dict[str, Any] = {}
    try:
        with w.tx() as tx:
            op = f.create_staff(tx)
            op2 = f.create_staff(tx)
            grants.publish_grant_policy(tx, created_by_user_id=op, grant_amount=100 * U, daily_cap=20, per_inviter_cap=20)
        info["operator"], info["operator2"] = str(op), str(op2)
        with w.tx() as tx:
            experimental_issue(tx, target=AccountKind.OPERATOR_EQUITY, amount=900 * U + 17, actor=op, reason="initial operator equity for the proof of concept")
        with w.tx() as tx:
            experimental_issue(tx, target=AccountKind.GRANT_BUDGET, amount=250 * U, actor=op, reason="welcome grant budget for the proof of concept")
        with w.tx() as tx:
            operator.operator_transfer(tx, source=AccountKind.OPERATOR_EQUITY, target=AccountKind.OPERATOR_FEES,
                                       amount=5 * U + 3, actor_user_id=op, reason="seed the fee float with a small amount")  # fmt: skip

        names = ["Alice", "Bob", "Carol", "Dave", "Erin", "Frank", "Grace", "Heidi", "Ivan", "Judy", "Kim", "Leo"]
        m = {n: w.member(n) for n in names}
        amounts = {"Bob": 137 * U + 123456, "Carol": 98 * U + 7, "Dave": 60 * U, "Erin": 45 * U + 999999,
                   "Frank": 30 * U, "Grace": 25 * U + 1, "Heidi": 1, "Ivan": 12 * U + 500000, "Judy": 20 * U,
                   "Kim": 0, "Leo": 0}  # fmt: skip
        for i, (n, a) in enumerate(amounts.items()):
            if a:
                with w.tx() as tx:
                    create_correction(tx, user_id=m[n].user_id, amount=a, reason=f"Proof of concept opening credit {n}",
                                      incident_ref=f"poc-{i}", created_by_user_id=op)  # fmt: skip
        # welcome grants: Kim and Leo credited (100 YAP each); Alice refused? Alice is the community owner: also invitees below
        inviter = m["Alice"].user_id
        outcomes = []
        for n in ("Kim", "Leo", "Ivan"):
            with w.tx() as tx:
                out = grants.claim_welcome_grant(tx, user_id=m[n].user_id, invitation_id=uuid4(), inviter_user_id=inviter)
            outcomes.append((n, out.status.value, None if out.refusal_reason is None else out.refusal_reason.value))
        info["grants"] = outcomes

        c1 = w.community(m["Alice"], [m["Bob"], m["Carol"], m["Dave"], m["Erin"], m["Kim"]], min_stake=U)
        c2 = w.community(m["Frank"], [m["Grace"], m["Heidi"], m["Ivan"], m["Judy"]], stake_cap=500 * U, min_stake=U)
        c3 = w.community(m["Leo"], [m["Alice"], m["Bob"], m["Judy"]], min_stake=U)
        info["communities"] = [str(c1), str(c2), str(c3)]

        # --- completed settlements (season 1) ---------------------------------------------------------------------------
        settled = create_market(w, m["Alice"], c1)
        sid = settled["market_id"]
        predict(m["Bob"], sid, "YES", 20 * U + 5)
        predict(m["Carol"], sid, "NO", 10 * U)
        predict(m["Dave"], sid, "YES", 3 * U)
        close(w, settled)
        assert propose(m["Alice"], sid, "YES").status_code == 201
        m["Bob"].post(f"/api/v1/markets/{sid}/comments", {"text": "Looks right to me."})
        w.advance_clock(25 * HOURS)
        w.run_worker()
        assert w.scalar("SELECT status FROM market WHERE id = %s", sid) == "SETTLED"
        voided = create_market(w, m["Alice"], c1)
        vid = voided["market_id"]
        predict(m["Carol"], vid, "YES", 4 * U)
        predict(m["Erin"], vid, "NO", 4 * U)
        close(w, voided)
        assert propose(m["Alice"], vid, "NO").status_code == 201
        # no reviewer: a dispute with fewer than two eligible voters voids the market (refund)
        m["Carol"].post(f"/api/v1/markets/{vid}/disputes", {"ground": "WRONG_OUTCOME", "reason": "It was YES."})
        w.run_worker()
        info["voided_status"] = w.scalar("SELECT status FROM market WHERE id = %s", vid)
        w.advance_clock(100 * 86400)  # a second season (forecast_score.season is the settlement quarter)
        for n in names:
            w.members[n] = w.second_client(m[n])
        m = dict(w.members)
        settled2 = create_market(w, m["Frank"], c2)
        s2 = settled2["market_id"]
        predict(m["Grace"], s2, "YES", 7 * U)
        predict(m["Ivan"], s2, "NO", 7 * U + 1)
        close(w, settled2)
        assert propose(m["Frank"], s2, "NO").status_code == 201
        w.advance_clock(25 * HOURS)
        w.run_worker()
        info["seasons"] = [r[0] for r in w.rows("SELECT DISTINCT season FROM forecast_score ORDER BY 1")]

        # --- completed challenge settlement ---------------------------------------------------------------------------
        ch_done = ch_create(w, m["Grace"], c2, m["Ivan"], a=10 * U, c=20 * U, accept_in=1000, close_in=1900)
        assert ch_accept(m["Ivan"], ch_done["challenge_id"], 10 * U, 5 * U).status_code == 200
        w.advance_clock(1901)
        w.run_worker()
        assert ch_propose(m["Grace"], ch_done["challenge_id"], "YES").status_code == 200
        assert m["Ivan"].post(f"/api/v1/challenges/{ch_done['challenge_id']}/confirmation").status_code == 200
        # --- open / in-flight items, all deadlines >= MIN_AHEAD from now ------------------------------------------------------
        open_m = create_market(w, m["Alice"], c1, **{}) if False else None
        body = lambda cid, **kw: market_body(w, cid, close_in=10 * HOURS, **kw)  # noqa: E731
        r = m["Alice"].post(f"/api/v1/communities/{c1}/markets", body(c1))
        assert r.status_code == 201, r.text
        open_id = r.json()["data"]["market_id"]
        predict(m["Bob"], open_id, "YES", 15 * U + 3)
        predict(m["Carol"], open_id, "NO", 6 * U)
        predict(m["Erin"], open_id, "YES", 2 * U)
        m["Dave"].post(f"/api/v1/markets/{open_id}/comments", {"text": "I am not sure about this one."})
        # a market with a proposal in its dispute window and an active dispute decided by a named reviewer
        r = m["Alice"].post(f"/api/v1/communities/{c1}/markets", {**market_body(w, c1, close_in=20 * 60, reviewer=m["Dave"]),})
        assert r.status_code == 201, r.text
        dm = r.json()["data"]["market_id"]
        predict(m["Bob"], dm, "YES", 8 * U)
        predict(m["Carol"], dm, "NO", 8 * U)
        close(w, r.json()["data"])
        assert propose(m["Alice"], dm, "NO").status_code == 201
        d = m["Bob"].post(f"/api/v1/markets/{dm}/disputes", {"ground": "WRONG_OUTCOME", "reason": "It was YES."})
        assert d.status_code == 201, d.text
        # a market closed and waiting for the proposal
        r = m["Alice"].post(f"/api/v1/communities/{c1}/markets", market_body(w, c1, close_in=20 * 60))
        cm = r.json()["data"]["market_id"]
        predict(m["Bob"], cm, "NO", 5 * U)
        predict(m["Erin"], cm, "YES", 5 * U)
        close(w, r.json()["data"])
        # a market with a proposal still in its window (no dispute)
        r = m["Alice"].post(f"/api/v1/communities/{c1}/markets", market_body(w, c1, close_in=20 * 60))
        pm = r.json()["data"]["market_id"]
        predict(m["Bob"], pm, "NO", 5 * U)
        predict(m["Dave"], pm, "YES", 5 * U)
        close(w, r.json()["data"])
        assert propose(m["Alice"], pm, "YES").status_code == 201
        info["markets"] = {"settled": sid, "voided": vid, "settled2": s2, "open": open_id, "disputed": dm, "closed": cm, "proposed": pm}

        # challenges: open (unaccepted), accepted, closed with a proposal, disputed
        def mk(proposer: str, opponent: str, cid: UUID, a: int, c: int, *, accept_in: float, close_in: float, **kw: Any) -> dict[str, Any]:
            return ch_create(w, m[proposer], cid, m[opponent], a=a, c=c, accept_in=accept_in, close_in=close_in, **kw)

        ch_open = mk("Grace", "Heidi", c2, 5 * U, 5 * U, accept_in=12 * HOURS, close_in=24 * HOURS)
        ch_acc = mk("Ivan", "Judy", c2, 8 * U, 6 * U, accept_in=3 * HOURS, close_in=12 * HOURS)
        assert ch_accept(m["Judy"], ch_acc["challenge_id"], 6 * U, 8 * U).status_code == 200
        ch_dis = mk("Bob", "Carol", c1, 9 * U, 9 * U, accept_in=1000, close_in=1900,
                    arbiter_member_id=w.member_id(c1, m["Erin"]))
        assert ch_accept(m["Carol"], ch_dis["challenge_id"], 9 * U, 9 * U, accept_arbiter=True).status_code == 200
        w.advance_clock(1901)
        w.run_worker()
        assert ch_propose(m["Bob"], ch_dis["challenge_id"], "YES").status_code == 200
        dsp = m["Carol"].post(f"/api/v1/challenges/{ch_dis['challenge_id']}/disagreement", {"reason": "The record says otherwise."})
        assert dsp.status_code == 200, dsp.text
        info["challenges"] = {"done": ch_done["challenge_id"], "open": ch_open["challenge_id"], "accepted": ch_acc["challenge_id"], "disputed": ch_dis["challenge_id"]}

        # an UNCLAIMED balance: Kim requests deletion with FORFEIT, grace period started (owner stands in for the
        # privacy flow, which has no API at this commit)
        w.owner.execute("UPDATE yapbet.app_user SET status = 'DELETION_PENDING' WHERE id = %s", (m["Kim"].user_id,))
        w.owner.execute(
            """INSERT INTO yapbet.deletion_request (user_id, requested_at, phase, remainder_handling, forfeit_acknowledged_at,
                      grace_started_at, effective_at)
               VALUES (%s, clock_timestamp(), 'PENDING', 'FORFEIT', clock_timestamp(), clock_timestamp(),
                       clock_timestamp() + interval '7 days')""", (m["Kim"].user_id,))  # fmt: skip
        w.owner.execute("""UPDATE yapbet.deletion_request SET effective_at = grace_started_at + interval '7 days' WHERE user_id = %s""", (m["Kim"].user_id,))
        with w.tx() as tx:
            unclaimed.sweep_forfeit(tx, m["Kim"].user_id)

        # signed heads for every community (the daily J4 job body)
        from yapbet.evidence import heads_job
        from yapbet.evidence import log as community_log

        heads_job.run(w.pool, w.signer, sign_missing=community_log.sign_missing_head, strict_lock_order=True)
        info["members"] = {n: str(x.user_id) for n, x in m.items()}
        info["offset_seconds"] = w.offset
        info["totals"] = {k: int(v) for k, v in w.rows("SELECT kind, sum(balance) FROM yapbet.ledger_account GROUP BY kind")}
    finally:
        w.pool.close()
        w.owner.close()
    return info


if __name__ == "__main__":
    import sys
    import tempfile
    from pathlib import Path

    from poc.common import make_env, template

    tmp = Path(tempfile.mkdtemp(prefix="poc-ds-"))
    cl = make_env(tmp / "secrets")
    cl.drop_database("poc_ds_dbg"); cl.drop_database("poc_tpl_dbg")
    template(cl, "poc_tpl_dbg")
    cl.create_database("poc_ds_dbg", template="poc_tpl_dbg")
    print(json.dumps(build(cl, "poc_ds_dbg"), indent=1, default=str)[:3000])
    del sys
