"""EXPERIMENTAL (standalone migration PoC): runs the experiments E1..E11 and writes poc/results/results.json.

    cd backend && PYTHONPATH=..:. YAPBET_TEST_PG_URL=... uv run python -m poc.run_poc [E1 E2 ...]
"""

from __future__ import annotations

import json
import secrets
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from poc import invariants as pinv
from poc.common import YAP, close_world, experimental_issue, make_env, reopen_world, template
from poc.dataset import build
from poc.migrate import PG_CONTAINER, Crash, Driver, Options, Refused, canon, sha
from tests.markets.world import Member, market_body
from tests.support.auth import login
from yapbet.ledger.contracts import AccountKind
from yapbet.transfers.deposits import ingest
from yapbet.transfers.deposits.attribution import FundingConfig

CFG = "/tmp/claude-1000/-home-rofl-Projects-YapChain/702f48e3-a9e4-4dd3-8748-3759f7610eb7/scratchpad/migpoc/net/yapbet-localnet.json"
OUT = Path(__file__).resolve().parent / "results"


class Ctx:
    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="poc-run-"))
        self.cl = make_env(self.tmp / "secrets")
        self.results: dict[str, Any] = {}
        self.n = 0
        self.e1db = ""
        self.base = "poc_base"
        self.info: dict[str, Any] = {}

    def clone(self, src: str, label: str) -> str:
        self.n += 1
        name = f"poc_{label}_{self.n}"
        self.cl.drop_database(name)
        self.cl.create_database(name, template=src)
        return name


def save(ctx: Ctx) -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / "results.json").write_text(json.dumps(ctx.results, indent=1, default=str))


def driver(ctx: Ctx, db: str, **kw: Any) -> Driver:
    return Driver(ctx.cl, db, ctx.info, Options(chain_cfg=CFG, outdir=ctx.tmp / "out", **kw))


def state(d: Driver) -> dict[str, Any]:
    return {"mode": d.mode(), "totals": d.totals(), "chain_rows": {t: int(d.sql(f"SELECT count(*) FROM yapbet.{t}")[0][0]) for t in ("chain_tx", "chain_network", "reserve_address", "migration_funding_tx")},
            "mode_rows": [r[0] for r in d.sql("SELECT kind FROM yapbet.deployment_mode_event ORDER BY seq")], "active_flags": [r[0] for r in d.sql("SELECT name FROM yapbet.system_flag WHERE active")]}


def final_checks(d: Driver) -> dict[str, Any]:
    """C2/C4/C5 style facts on a migrated database."""
    n_fund = int(d.sql("SELECT count(*) FROM yapbet.posting WHERE kind='MIGRATION_FUNDING'")[0][0])
    per_tx = d.sql("SELECT yap_tx_id, count(*) FROM yapbet.posting WHERE yap_tx_id IS NOT NULL GROUP BY 1 HAVING count(*) > 1")
    t = d.totals()
    mirror = -(t["CHAIN_RESERVE"] + t["NETWORK_FEES"])
    lia = t["MEMBER"] + t["MARKET_ESCROW"] + t["CHALLENGE_ESCROW"] + t["UNCLAIMED"] + t.get("PENDING_WITHDRAWAL", 0) + t.get("SUSPENSE_DEPOSIT", 0)
    ops = t["OPERATOR_EQUITY"] + t["GRANT_BUDGET"] + t["OPERATOR_FEES"]
    dep = int(d.sql("SELECT count(*) FROM yapbet.deposit d JOIN yapbet.migration_funding_tx m ON m.yap_tx_id = d.yap_tx_id")[0][0])
    return {"migration_funding_postings": n_fund, "postings_sharing_a_yap_tx_id": len(per_tx), "issuance_balance": t["ISSUANCE"], "mirror": mirror,
            "coverage_base_plus_operator_funds": lia + ops, "identity_holds": mirror == lia + ops, "deposit_rows_for_funding_tx": dep,
            "backed_invariants": pinv.run(d.w.owner, "BACKED"), "audit_events": [list(r) for r in d.sql("SELECT seq, action FROM yapbet.audit_event WHERE action = 'DEPLOYMENT_MODE_MIGRATED'")]}


def member(d: Driver, name: str) -> Member:
    from fastapi.testclient import TestClient
    uid = UUID(ctx_info["members"][name])
    client = TestClient(d.w.app, raise_server_exceptions=False)
    return Member(name, uid, client, login(client, d.w.pool, uid))


ctx_info: dict[str, Any] = {}


def e1(ctx: Ctx) -> None:
    db = ctx.clone(ctx.base, "e1")
    d = driver(ctx, db, option="retire", senders=["alice"])
    t0 = time.perf_counter()
    R = d.run()
    R["wall_seconds"] = time.perf_counter() - t0
    R["final_state"] = state(d)
    R["final_checks"] = final_checks(d)
    # resumption: gameplay works again after the lifts (a prediction by an existing member, API path)
    bob = member(d, "Bob")
    resp = bob.post(f"/api/v1/markets/{ctx.info['markets']['open']}/predictions", {"side": "YES", "stake": str(YAP // 10), "influence_declaration": "NO"})
    R["resumption_prediction_status"] = resp.status_code
    R["withdrawals_frozen_still_active"] = "withdrawals_frozen" in R["final_state"]["active_flags"]
    ctx.results["E1"] = R
    ctx.e1db = db
    d.close()


def e2(ctx: Ctx) -> None:
    db = ctx.clone(ctx.base, "e2")
    d = driver(ctx, db, option="fund_all", senders=["alice", "carol"])
    R = d.run()
    R["final_state"] = state(d)
    R["final_checks"] = final_checks(d)
    ctx.results["E2"] = R
    d.close()


def e3(ctx: Ctx) -> None:
    out: dict[str, Any] = {}
    # a: real under-funding by 1 yip on the chain: S6 refuses; nothing is written to the chain tables or the ledger
    db = ctx.clone(ctx.base, "e3a")
    d = driver(ctx, db, option="retire", senders=["bob"], underfund_by=1)
    before = None
    try:
        d.run()
    except Refused as exc:
        out["a_underfund_real"] = {"refused": True, "why": str(exc)[:200]}
    out["a_state_after"] = state(d)
    del before
    d.close()
    # b..e: crafted cut transactions, DB-level defence (no chain funds needed)
    for label, kw in (("b_underfunded_chain_tx", {"delta": -1}), ("c_overfunded_chain_tx", {"delta": +1}), ("d_wrong_manifest_total", {"manifest_delta": 1}),
                      ("e_sender_inside_reserve", {"sender_in_r": True}), ("f_no_funding_verified_journal", {"no_journal": True}), ("g_no_freezes", {"no_freeze": True})):
        db = ctx.clone(ctx.base, "e3b")
        d = driver(ctx, db, option="retire", senders=["alice"])
        try:
            res = crafted_cut(d, **kw)
        except Exception as exc:  # noqa: BLE001
            res = {"error": repr(exc)}
        res["state_after"] = state(d)
        out[label] = res
        d.close()
    ctx.results["E3"] = out


def crafted_cut(d: Driver, *, delta: int = 0, manifest_delta: int = 0, sender_in_r: bool = False, no_journal: bool = False, no_freeze: bool = False) -> dict[str, Any]:
    d.s1_freeze() if not no_freeze else None
    d.s1b_retire()
    snap = d.snapshot()
    snap["backup"] = {"sha256": "n/a (crafted)"}
    lia = d.s3_manifest_draft(snap)
    chain = d.s4_chain()
    draft = d.draft(snap, lia, chain)
    n = lia["N"]
    hot = chain["reserve"]["hot"]
    tx = {"yap_tx_id": secrets.token_hex(32), "cometbft_tx_hash": secrets.token_hex(32), "height": 3, "index": 0, "block_time_ms": 1_700_000_000_000, "op": "TRANSFER",
          "sender": chain["reserve"]["cold"] if sender_in_r else d.tools("ident")["addresses"]["alice"], "recipient": hot, "amount": n + delta, "fee": 1000, "nonce": 0, "memo": ""}
    final = {**draft, "funding_txs": [tx], "funded_total": n + manifest_delta}
    mh = sha(canon(final))
    man = {"final": final, "manifest_hash": mh.hex()}
    if not no_journal:
        d.jwrite("FUNDING_VERIFIED", "DONE", mh, {})
    try:
        d.s9_cut(man)
        return {"cut_committed": True}
    except psycopg.Error as exc:
        return {"cut_committed": False, "refused_by": type(exc).__name__, "message": str(exc).splitlines()[0][:200]}


CRASH_POINTS = ["mid:S1_freeze", "after:S1_freeze", "after:S1b_retire", "mid:S2_snapshot", "after:S2_snapshot", "after:S3_liability", "after:S4_chain", "mid:S5_send_0",
                "after:S5_send_0", "after:S5_fund", "after:S6_observe", "after:S7_manifest", "S9:after-register", "S9:after-chain-rows", "S9:before-commit",
                "S9:after-commit", "after:S9_cut", "after:S10_reconcile", "after:S11_verify"]


def e4(ctx: Ctx) -> None:
    db = ctx.clone(ctx.base, "e4")
    log: list[dict[str, Any]] = []
    for cp in CRASH_POINTS:
        d = driver(ctx, db, option="retire", senders=["alice"], crash_at=cp)
        try:
            d.run()
            log.append({"crash_point": cp, "crashed": False})
        except Crash:
            log.append({"crash_point": cp, "crashed": True, "state": {k: v for k, v in state(d).items() if k != "totals"}})
        finally:
            d.close()
    d = driver(ctx, db, option="retire", senders=["alice"])
    R = d.run()
    chain_txs = d.sql("SELECT count(*) FROM yapbet.chain_tx")[0][0]
    hot = R["S4"]["reserve"]["hot"]
    on_chain = d.tools("scan", "--hot", hot, "--from-height", "1")["txs"]
    ctx.results["E4"] = {"crash_cycles": log, "final_state": state(d), "final_checks": final_checks(d), "chain_tx_rows": chain_txs, "funding_txs_on_chain_to_reserve": len(on_chain),
                         "journal_steps": [list(r) for r in d.sql("SELECT step, state, count(*) FROM yapbet.migration_journal GROUP BY 1,2 ORDER BY min(id)")],
                         "s11": R["S11"]["tables_differing"], "reserve": R["S10"]["reconcile"]["result"]}
    d.close()


def post_cut_clone(ctx: Ctx, label: str) -> Driver:
    db = ctx.clone(ctx.e1db, label)
    return driver(ctx, db, option="retire", senders=["alice"])


def e5_e6(ctx: Ctx) -> None:
    # E5: the marker predicate; E6: chain_ingest after the cut
    d = post_cut_clone(ctx, "e5")
    ftx = d.sql("SELECT encode(yap_tx_id,'hex') FROM yapbet.migration_funding_tx")[0][0]
    with d.w.pool.connection() as conn:
        with_marker = [x.hex() for x in ingest.pending_arrivals(conn)]
        conn.rollback()
        ingest.EXCLUDE_MIGRATION_FUNDING = False
        try:
            without = [x.hex() for x in ingest.pending_arrivals(conn)]
            conn.rollback()
        finally:
            ingest.EXCLUDE_MIGRATION_FUNDING = True
    neg: dict[str, Any] = {}
    ingest.EXCLUDE_MIGRATION_FUNDING = False
    try:
        rep = ingest.run_once(d.w.pool, FundingConfig(), strict_lock_order=True)
        neg["ingest_without_marker"] = {"outcomes": {str(k): v for k, v in rep.outcomes.items()}}
    except Exception as exc:  # noqa: BLE001
        neg["ingest_without_marker"] = {"exception": repr(exc)[:300]}
    finally:
        ingest.EXCLUDE_MIGRATION_FUNDING = True
    neg["deposit_rows_for_funding_tx"] = int(d.sql("SELECT count(*) FROM yapbet.deposit WHERE yap_tx_id = %s", bytes.fromhex(ftx))[0][0])
    neg["postings_for_funding_tx"] = int(d.sql("SELECT count(*) FROM yapbet.posting WHERE yap_tx_id = %s", bytes.fromhex(ftx))[0][0])
    neg["ledger_after_negative_test"] = d.totals()
    ctx.results["E5"] = {"funding_tx": ftx, "pending_arrivals_with_marker_predicate": with_marker, "pending_arrivals_without": without, **neg}
    d.close()
    d = post_cut_clone(ctx, "e6")
    bal0 = d.totals()
    other = d.tools("send", "--sender", "dave", "--to", json.loads(Path(d.o.chain_cfg).read_text()) and d.sql("SELECT address FROM yapbet.reserve_address WHERE role='HOT'")[0][0], "--amount", str(3 * YAP), "--memo", "756e72656c61746564")
    d.tools("tick")
    w1 = d.tools("watch", *d.gw())
    rep = ingest.run_once(d.w.pool, FundingConfig(), strict_lock_order=True)
    dep = d.sql("SELECT encode(yap_tx_id,'hex'), status::text FROM yapbet.deposit")
    ftx_dep = int(d.sql("SELECT count(*) FROM yapbet.deposit WHERE yap_tx_id = %s", bytes.fromhex(ftx))[0][0])
    rec = d.tools("reconcile", *d.gw())
    ctx.results["E6"] = {"unrelated_tx": other, "watch": w1, "ingest_outcomes": {str(k): v for k, v in rep.outcomes.items()}, "deposits": dep, "deposit_rows_for_funding_tx": ftx_dep,
                         "suspense_delta": d.totals()["SUSPENSE_DEPOSIT"] - bal0["SUSPENSE_DEPOSIT"], "reconcile_after": rec, "backed_invariants": pinv.run(d.w.owner, "BACKED")}
    d.close()


def e7_e8(ctx: Ctx) -> None:
    out: dict[str, Any] = {}
    db = ctx.clone(ctx.base, "e7")
    d = driver(ctx, db, option="retire", senders=["alice"])

    def attempt(label: str, fn: Any) -> None:
        try:
            fn()
            out[label] = {"accepted": True}
        except psycopg.Error as exc:
            out[label] = {"refused": True, "error": type(exc).__name__, "message": str(exc).splitlines()[0][:180]}
        except Exception as exc:  # noqa: BLE001
            out[label] = {"refused": True, "error": type(exc).__name__, "message": str(exc)[:180]}

    own = d.w.owner
    eco = d.sql("SELECT economy_id FROM yapbet.deployment_mode_event")[0][0]
    attempt("E7a_mode_row_alone", lambda: own.execute("INSERT INTO yapbet.deployment_mode_event (kind, from_mode, to_mode, economy_id, manifest_hash, funded_total) VALUES ('MIGRATION','STANDALONE','YAPCHAIN_BACKED',%s,%s,1)", (eco, b"x" * 32)))
    attempt("E7b_chain_network_while_standalone", lambda: own.execute("INSERT INTO yapbet.chain_network (chain_id, genesis_hash, protocol_version, address_hrp, min_fee, account_creation_fee, max_memo_bytes, max_tx_ttl_ms, second_node_threshold, cursor_height) VALUES ('x',%s,2,'tyap',1000,1000000,128,3600000,1,0)", (b"g" * 32,)))

    def journal_and_mode() -> None:
        mh = b"y" * 32
        d.jwrite("FUNDING_VERIFIED", "DONE", mh, {})
        d.s1_freeze()
        own.execute("INSERT INTO yapbet.deployment_mode_event (kind, from_mode, to_mode, economy_id, manifest_hash, funded_total) VALUES ('MIGRATION','STANDALONE','YAPCHAIN_BACKED',%s,%s,1)", (eco, mh))

    attempt("E7c_mode_row_with_journal_and_freezes_but_no_ledger_facts", journal_and_mode)
    out["E7d_env_flag_only"] = {"note": "no process-start assertion exists in the PoC (YAPBET_DEPLOYMENT_MODE is part of the architecture, not built here): UNPROVEN"}
    out["E7_state_after"] = state(d)
    d.close()
    # E8 on a post-cut clone
    d = post_cut_clone(ctx, "e8")
    own = d.w.owner

    def issue() -> None:
        with d.w.tx() as tx:
            experimental_issue(tx, target=AccountKind.GRANT_BUDGET, amount=YAP, actor=d.op, reason="issuance after the migration must be refused")

    attempt("E8a_issuance_funding_after_cut", issue)
    attempt("E8b_second_mode_row", lambda: own.execute("INSERT INTO yapbet.deployment_mode_event (kind, from_mode, to_mode, economy_id, manifest_hash, funded_total) VALUES ('MIGRATION','STANDALONE','YAPCHAIN_BACKED',%s,%s,1)", (eco, b"z" * 32)))
    ftx = bytes(d.sql("SELECT yap_tx_id FROM yapbet.migration_funding_tx")[0][0])

    def replay() -> None:
        from yapbet.db.tx import LockTracker, Tx
        from yapbet.ledger.contracts import PostingKind
        from yapbet.ledger.posting import Entry, create_account, lock_accounts, post
        with own.transaction():
            tx = Tx(own, LockTracker(strict=False))
            iss, cr = create_account(tx, AccountKind.ISSUANCE), create_account(tx, AccountKind.CHAIN_RESERVE)
            lock_accounts(tx, (iss, cr))
            post(tx, PostingKind.MIGRATION_FUNDING, "replay-1", [Entry(cr, -5), Entry(iss, 5)], yap_tx_id=ftx, actor_user_id=d.op, reason="replay of a migration funding posting")

    attempt("E8c_migration_funding_replay", replay)
    attempt("E8d_issuance_above_zero_via_raw_balance_check", lambda: own.execute("UPDATE yapbet.ledger_account SET balance = 5 WHERE kind = 'ISSUANCE'"))
    out["E8_state_after"] = state(d)
    out["E8_invariants"] = pinv.run(d.w.owner, "BACKED")
    ctx.results["E7_E8"] = out
    d.close()


def e9(ctx: Ctx) -> None:
    db = ctx.clone(ctx.base, "e9")
    d = driver(ctx, db, option="retire", senders=["alice"])
    R = d.run(until="S8")
    hot = R["S4"]["reserve"]["hot"]
    chain_before = d.tools("balance", "--to", hot)
    ab = d.abort()
    after = d.snapshot(R["S2"])
    diff = [k for k in R["S2"]["tables"] if R["S2"]["tables"][k] != after["tables"].get(k)]
    bob = member(d, "Bob")
    resp = bob.post(f"/api/v1/markets/{ctx.info['markets']['open']}/predictions", {"side": "YES", "stake": str(YAP // 10), "influence_declaration": "NO"})
    try:
        d.s9_cut(R["S7"])
        refused_after_abort = None
    except Exception as exc:  # noqa: BLE001
        refused_after_abort = repr(exc)[:160]
    ctx.results["E9"] = {"abort": ab, "state": state(d), "tables_differing_from_S2": diff, "funds_on_reserve_address": chain_before, "prediction_after_abort": resp.status_code,
                         "standalone_invariants": pinv.run(d.w.owner, "STANDALONE"), "cut_after_abort": refused_after_abort}
    d.close()


def e10_e11(ctx: Ctx) -> None:
    out: dict[str, Any] = {}
    db = ctx.clone(ctx.base, "e10")
    d = driver(ctx, db, option="retire", senders=["alice"])
    alice = member(d, "Alice")
    r = alice.post(f"/api/v1/communities/{ctx.info['communities'][0]}/markets", market_body(d.w, UUID(ctx.info["communities"][0]), close_in=20 * 60))
    out["census_item_created"] = r.status_code
    pf = d.preflight(need_chain=False)
    out["preflight_ok"] = pf["ok"]
    out["census"] = pf["P11_census"]
    try:
        d.run()
        out["run"] = "proceeded"
    except Refused as exc:
        out["run"] = "refused: " + str(exc)[:160]
    out["state_after_refusal"] = state(d)
    d.close()
    # E11: restore the pre-cut backup of E1 into a scratch database and run the preflight on it
    src = next((ctx.tmp / "out").glob(f"{ctx.e1db}-pre-cut.dump"))
    scratch = f"poc_restore_{ctx.n}"
    ctx.cl.drop_database(scratch)
    ctx.cl.create_database(scratch)
    r = subprocess.run(["docker", "exec", "-i", PG_CONTAINER, "pg_restore", "-U", "postgres", "-d", scratch], input=src.read_bytes(), capture_output=True, timeout=300, check=False)
    out["E11_restore_rc"] = r.returncode
    out["E11_restore_stderr"] = r.stderr.decode()[-300:]
    d = driver(ctx, scratch, option="retire", senders=["alice"])
    out["E11_preflight"] = {k: (v if not isinstance(v, dict) else {kk: vv for kk, vv in v.items() if kk in ("ok", "value", "L", "N_if_retire", "count")}) for k, v in d.preflight(need_chain=False).items()}
    d.close()
    ctx.results["E10_E11"] = out


def e12(ctx: Ctx) -> None:
    """C5: the amended ACC-2 equals the repository's ACC-2 on BACKED data and flags crafted bad debits."""
    from tests.support import factories as f
    from yapbet.db.tx import transaction
    from yapbet.ledger.accounts import bootstrap_singletons
    from yapbet.ledger.invariants import QUERIES, run_query
    db = ctx.cl and f"poc_e12_{ctx.n + 1}"
    ctx.cl.drop_database(db)
    ctx.cl.create_database(db, template="poc_tpl")
    w = reopen_world(ctx.cl, db)
    with transaction(w.pool, strict_lock_order=True) as tx:
        bootstrap_singletons(tx)
    reserve = f.setup_chain(w.owner)
    users = []
    for amount in (5 * YAP, 7 * YAP + 3, 1):
        with transaction(w.pool, strict_lock_order=True) as tx:
            u = f.create_user(tx)
            f.credit_member_deposit(tx, w.owner, reserve, u, amount)
            users.append(u)
    orig = next(c for c in QUERIES if c.acc == "ACC-2")

    def both() -> tuple[set[str], set[str]]:
        a = {str(r[0]) for r in w.owner.execute(orig.sql.replace("FROM posting", "FROM yapbet.posting").replace("JOIN entry", "JOIN yapbet.entry")).fetchall()} if False else None
        del a
        w.owner.execute("SET search_path = yapbet")
        o = {str(r[0]) for r in w.owner.execute(orig.sql).fetchall()}
        m = {str(r[0]) for r in w.owner.execute(pinv.ACC2_AMENDED.sql).fetchall()}
        return o, m

    valid_o, valid_m = both()
    op = f.create_staff(w.owner) if False else None
    del op
    with transaction(w.pool, strict_lock_order=True) as tx:
        staff = f.create_staff(tx)
    cr = w.owner.execute("SELECT id FROM yapbet.ledger_account WHERE kind='CHAIN_RESERVE'").fetchone()[0]
    ty = w.owner.execute("SELECT yap_tx_id FROM yapbet.chain_tx LIMIT 1").fetchone()[0]
    adm = w.db.admin()
    adm.execute("SET search_path = yapbet")
    adm.execute("SET session_replication_role = replica")

    def craft(kind: str, key: str, txid: bytes | None) -> str:
        pid = adm.execute("SELECT gen_random_uuid()").fetchone()[0]
        adm.execute("INSERT INTO yapbet.posting (id, kind, idempotency_key, t, yap_tx_id, actor_user_id, reason) VALUES (%s,%s,%s,clock_timestamp(),%s,%s,%s)",
                        (pid, kind, key, txid, staff, "crafted for the equivalence experiment"))
        adm.execute("INSERT INTO yapbet.entry (posting_id, account_id, amount) VALUES (%s,%s,-5)", (pid, cr))
        return str(pid)

    a = craft("RESERVE_LOSS", "crafted-a", secrets.token_bytes(32))
    mf_unmarked = craft("MIGRATION_FUNDING", "crafted-c", secrets.token_bytes(32))
    adm.execute("SET session_replication_role = DEFAULT")
    o1, m1 = both()
    # D: a marked migration funding debit equal to its chain_tx amount: the repository query flags it (kind unknown), the amended one accepts it
    adm.execute("SET session_replication_role = replica")
    nid = secrets.token_bytes(32)
    adm.execute("""INSERT INTO yapbet.chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce, memo)
                   VALUES (%s,%s,999,0,1700000000000,'TRANSFER',%s,%s,9,1000,77,'')""", (nid, secrets.token_bytes(32), f.tyap_address(), reserve.hot))
    ty2 = (nid, 9)
    pid = adm.execute("SELECT gen_random_uuid()").fetchone()[0]
    adm.execute("INSERT INTO yapbet.posting (id, kind, idempotency_key, t, yap_tx_id, actor_user_id, reason) VALUES (%s,'MIGRATION_FUNDING','crafted-d',clock_timestamp(),%s,%s,'crafted marked funding for the equivalence experiment')", (pid, ty2[0], staff))
    adm.execute("INSERT INTO yapbet.entry (posting_id, account_id, amount) VALUES (%s,%s,%s)", (pid, cr, -ty2[1]))
    adm.execute("INSERT INTO yapbet.migration_funding_tx (yap_tx_id, mode_event_seq, amount) VALUES (%s,1,%s)", (ty2[0], ty2[1]))
    adm.execute("SET session_replication_role = DEFAULT")
    o2, m2 = both()
    ctx.results["E12_acc2_equivalence"] = {
        "valid_backed_data": {"original": sorted(valid_o), "amended": sorted(valid_m), "equal": valid_o == valid_m, "deposits": 3},
        "crafted_RESERVE_LOSS_debit": {"original_flags": a in o1, "amended_flags": a in m1},
        "crafted_MIGRATION_FUNDING_without_marker": {"original_flags": mf_unmarked in o1, "amended_flags": mf_unmarked in m1},
        "crafted_MIGRATION_FUNDING_with_marker": {"original_flags": str(pid) in o2, "amended_flags": str(pid) in m2},
        "non_migration_rows_identical": {x for x in o2 if x != str(pid)} == {x for x in m2 if x not in (str(pid),)} or None,
    }
    close_world(w)


EXPS = {"E1": e1, "E2": e2, "E3": e3, "E4": e4, "E5": e5_e6, "E7": e7_e8, "E9": e9, "E10": e10_e11, "E12": e12}


def main() -> None:
    ctx = Ctx()
    cl = ctx.cl
    for n in ("poc_tpl", "poc_base"):
        cl.drop_database(n)
    template(cl, "poc_tpl")
    cl.create_database("poc_base", template="poc_tpl")
    t0 = time.perf_counter()
    ctx.info = build(cl, "poc_base")
    ctx_info.update(ctx.info)
    ctx.results["dataset"] = {"build_seconds": time.perf_counter() - t0, **{k: ctx.info[k] for k in ("grants", "seasons", "totals", "markets", "challenges")}}
    which = sys.argv[1:] or ["E1", "E2", "E3", "E4", "E5", "E7", "E9", "E10", "E12"]
    for name in which:
        t = time.perf_counter()
        try:
            EXPS[name](ctx)
        except Exception as exc:  # noqa: BLE001
            ctx.results[name] = {"error": repr(exc), "trace": traceback.format_exc()[-2500:]}
        ctx.results.setdefault("_seconds", {})[name] = time.perf_counter() - t
        save(ctx)
    print(json.dumps({k: (v if k != "dataset" else "ok") for k, v in ctx.results.items() if "error" in json.dumps(v, default=str)[:200]}, default=str)[:3000])


if __name__ == "__main__":
    main()
