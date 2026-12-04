"""EXPERIMENTAL (standalone migration PoC): the migration driver (design sections 3 to 12).

Each step is journalled (``migration_journal``), re-runnable and checked against ledger and chain facts, never against
the journal alone. Crash points are injected with ``crash_at`` (``before:S`` / ``mid:S`` / ``after:S`` and the S9
points). The funding key is the localnet dev wallet's ``--senders`` accounts and never enters this process: the
operator's transfer is signed by ``chain_tools.py`` (gateway virtualenv) through the pinned `yap` CLI image.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from poc import invariants as pinv
from poc.common import (REPO, YAP, World, close_world, experimental_retire, reopen_world)
from yapbet.audit import events
from yapbet.db.tx import LockTracker, Tx
from yapbet.evidence import heads_job
from yapbet.evidence import log as community_log
from yapbet.freeze import flags
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.posting import Entry, create_account, lock_accounts, post
from yapbet.transfers.chain_setup import NetworkSpec, register_network, register_reserve_address

GATEWAY_PY = REPO / "gateway" / ".venv" / "bin" / "python"
CHAIN_TOOLS = REPO / "poc" / "chain_tools.py"
PG_CONTAINER = "yapbetmig-pg"
WINDOW_CEILING_S = 3600
MARGIN_S = 900
MEMO_PREFIX = bytes.fromhex("594d01")  # "YM" 0x01 (design D5: deliberately not the anchor prefix "YB")

# tables whose state is operational or additive; never part of the "unchanged" digest
EXCLUDED = {"test_clock", "test_effect", "system_flag", "invariant_check_run", "worker_heartbeat", "deployment_mode_event",
            "migration_journal", "migration_funding_tx", "chain_network", "reserve_address", "chain_tx", "idempotency_record"}


class Crash(Exception):
    """Injected crash (the process dies at that point; state is whatever was committed)."""


class Refused(Exception):
    """A step refused to proceed (fail closed)."""


def canon(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def sha(b: bytes) -> bytes:
    return hashlib.sha256(b).digest()


@dataclass
class Options:
    option: str = "retire"  # D1-a "retire" or D1-b "fund_all"
    senders: list[str] = field(default_factory=lambda: ["alice"])  # operator funding accounts (dev wallet)
    chain_cfg: str = ""
    outdir: Path = Path("/tmp/poc-out")
    crash_at: str | None = None
    operator: str = "operator-1"
    approver: str = "operator-2"
    underfund_by: int = 0  # E3a: really send N - this
    skip_census_refusal: bool = False


class Driver:
    def __init__(self, cluster: Any, dbname: str, info: dict[str, Any], opts: Options) -> None:
        self.cluster, self.dbname, self.info, self.o = cluster, dbname, info, opts
        self.w: World = reopen_world(cluster, dbname)
        self.timing: dict[str, float] = {}
        self.o.outdir.mkdir(parents=True, exist_ok=True)
        self.op = UUID(info["operator"])
        self.op2 = UUID(info["operator2"])
        self.w.owner.execute("SET search_path = yapbet")
        self.mid = self._migration_id()

    def close(self) -> None:
        close_world(self.w)

    # ------------------------------------------------------------------ journal
    def _migration_id(self) -> UUID:
        row = self.w.owner.execute("SELECT migration_id FROM yapbet.migration_journal ORDER BY id LIMIT 1").fetchone()
        return UUID(str(row[0])) if row else uuid4()

    def jwrite(self, step: str, state: str, inputs: bytes | None = None, outputs: Any = None, operator: str | None = None) -> None:
        self.w.owner.execute(
            "INSERT INTO yapbet.migration_journal (migration_id, step, state, inputs_hash, outputs, operator) VALUES (%s,%s,%s,%s,%s,%s)",
            (self.mid, step, state, inputs, json.dumps(outputs if outputs is not None else {}, default=str), operator or self.o.operator))

    def jdone(self, step: str) -> tuple[bytes | None, Any] | None:
        r = self.w.owner.execute(
            "SELECT inputs_hash, outputs FROM yapbet.migration_journal WHERE migration_id=%s AND step=%s AND state='DONE' ORDER BY id DESC LIMIT 1",
            (self.mid, step)).fetchone()
        return None if r is None else (None if r[0] is None else bytes(r[0]), r[1])

    def crash(self, point: str) -> None:
        if self.o.crash_at == point:
            raise Crash(point)

    def step(self, name: str, fn: Any, inputs: bytes | None = None) -> Any:
        """Run one journalled step; a DONE row with the same inputs is a skip (returns the stored outputs)."""
        done = self.jdone(name)
        if done is not None and done[0] == inputs:
            self.timing.setdefault(name, 0.0)
            return done[1]
        self.crash(f"before:{name}")
        self.jwrite(name, "STARTED", inputs)
        self.crash(f"mid:{name}")
        t0 = time.perf_counter()
        out = fn()
        self.timing[name] = time.perf_counter() - t0
        self.crash(f"after:{name}")
        self.jwrite(name, "DONE", inputs, out)
        return json.loads(json.dumps(out, default=str))

    # ------------------------------------------------------------------ helpers
    def sql(self, q: str, *p: Any) -> list[Any]:
        return self.w.owner.execute(q, p).fetchall()  # type: ignore[arg-type]

    def tools(self, *args: str) -> Any:
        r = subprocess.run([str(GATEWAY_PY), str(CHAIN_TOOLS), *args, "--cfg", self.o.chain_cfg], capture_output=True, text=True, timeout=300, check=False)
        if r.returncode != 0:
            raise Refused(f"chain_tools {args[0]}: {r.stderr[-600:]}{r.stdout[-300:]}")
        return json.loads(r.stdout.strip().splitlines()[-1])

    def gw(self) -> list[str]:
        c = self.cluster
        return ["--db-url", c.url("yapbet_gateway_login", self.dbname), "--pw-file", str(c.password_file("yapbet_gateway_login"))]

    def totals(self) -> dict[str, int]:
        return {k: int(v) for k, v in self.sql("SELECT kind, coalesce(sum(balance),0) FROM ledger_account GROUP BY kind")}

    def mode(self) -> str:
        return str(self.sql("SELECT yapbet.current_mode()")[0][0])

    # ------------------------------------------------------------------ S0 preflight
    def preflight(self, *, need_chain: bool = True) -> dict[str, Any]:
        checks: dict[str, Any] = {}
        rev = self.sql("SELECT version_num FROM yapbet.alembic_version")[0][0] if self._has("alembic_version") else None
        checks["P1_revision"] = {"ok": rev == "0099", "value": rev}
        checks["P2_mode"] = {"ok": self.mode() == "STANDALONE" and not self.sql("SELECT 1 FROM yapbet.deployment_mode_event WHERE kind='MIGRATION'"), "value": self.mode()}
        fails = pinv.run(self.w.owner, "STANDALONE")
        checks["P3_invariants"] = {"ok": not fails, "failures": list(fails), "ran": pinv.ran(self.w.owner, "STANDALONE")}
        t = self.totals()
        chain_rows = sum(int(self.sql(f"SELECT count(*) FROM yapbet.{x}")[0][0]) for x in ("chain_tx", "chain_network", "reserve_address", "deposit", "withdrawal"))
        negative = int(self.sql("SELECT count(*) FROM yapbet.ledger_account WHERE balance < 0 AND kind NOT IN ('ISSUANCE','CHAIN_RESERVE')")[0][0])
        checks["P4_standalone_state"] = {"ok": chain_rows == 0 and negative == 0 and t.get("PENDING_WITHDRAWAL", 0) == 0 and t.get("SUSPENSE_DEPOSIT", 0) == 0
                                         and t.get("NETWORK_FEES", 0) == 0 and t.get("CHAIN_RESERVE", 0) == 0 and -t["ISSUANCE"] == sum(v for k, v in t.items() if k != "ISSUANCE"),
                                         "chain_rows": chain_rows}
        checks["P5_liability"] = self.liability()
        census = self.census()
        checks["P11_census"] = {"ok": census["count"] == 0 or self.o.skip_census_refusal, **census}
        if need_chain:
            ident = self.tools("ident")
            need = checks["P5_liability"]["N_if_fund_all"] + 5 * YAP
            bal = {s: self.tools("balance", "--to", ident["addresses"][s])["balance"] for s in self.o.senders}
            checks["P7_chain"] = {"ok": ident["chain_id"] == json.loads(Path(self.o.chain_cfg).read_text())["chain_id"], "chain_id": ident["chain_id"], "height": ident["height"]}
            checks["P9_funding_balance"] = {"ok": sum(bal.values()) >= need, "balances": bal, "need_at_most": need}
        checks["ok"] = all(v["ok"] for k, v in checks.items() if isinstance(v, dict) and "ok" in v)
        return checks

    def _has(self, table: str) -> bool:
        return bool(self.sql("SELECT 1 FROM information_schema.tables WHERE table_schema='yapbet' AND table_name=%s", table))

    def liability(self) -> dict[str, Any]:
        t = self.totals()
        L = t["MEMBER"] + t["MARKET_ESCROW"] + t["CHALLENGE_ESCROW"] + t.get("PENDING_WITHDRAWAL", 0) + t.get("SUSPENSE_DEPOSIT", 0) + t["UNCLAIMED"]
        O = t["OPERATOR_EQUITY"] + t["GRANT_BUDGET"] + t["OPERATOR_FEES"]
        return {"ok": -t["ISSUANCE"] == L + O, "L": L, "O": O, "N_if_fund_all": L + O, "N_if_retire": L, "issuance": -t["ISSUANCE"],
                "members": t["MEMBER"], "market_escrow": t["MARKET_ESCROW"], "challenge_escrow": t["CHALLENGE_ESCROW"], "unclaimed": t["UNCLAIMED"],
                "operator_equity": t["OPERATOR_EQUITY"], "grant_budget": t["GRANT_BUDGET"], "operator_fees": t["OPERATOR_FEES"]}

    def census(self) -> dict[str, Any]:
        lo, hi = f"{0}", f"{WINDOW_CEILING_S + MARGIN_S}"
        rows = []
        for table, col in (("market", "next_due_at"), ("challenge", "next_due_at")):
            for r in self.sql(f"SELECT id, {col} FROM yapbet.{table} WHERE {col} IS NOT NULL AND {col} <= yapbet.yb_now() + make_interval(secs => %s)", float(hi)):
                rows.append({"table": table, "id": str(r[0]), "due": str(r[1])})
        del lo
        return {"count": len(rows), "items": rows[:20], "window_s": int(hi)}

    # ------------------------------------------------------------------ S1 freeze
    def s1_freeze(self) -> dict[str, Any]:
        with self.w.tx() as tx:
            st = flags.raise_freeze(tx, set(flags.ALL_FLAGS), cause=flags.FreezeCause.MANUAL, reason=f"MIGRATION {self.mid}", set_by="migration-driver")
        # api and worker are not running in the PoC; the final signed heads pass is the J4 job body
        rep = heads_job.run(self.w.pool, self.w.signer, sign_missing=community_log.sign_missing_head, strict_lock_order=True)
        return {"frozen": sorted(str(k) for k in st), "heads_signed": getattr(rep, "signed", None) if rep is not None else None}

    def s1b_retire(self) -> dict[str, Any]:
        if self.o.option != "retire":
            return {"retired": {}}
        t, out = self.totals(), {}
        for kind in (AccountKind.GRANT_BUDGET, AccountKind.OPERATOR_EQUITY, AccountKind.OPERATOR_FEES):
            amount = t[kind.value]
            if amount:
                with self.w.tx() as tx:
                    experimental_retire(tx, source=kind, amount=amount, actor=self.op, reason=f"migration {self.mid}: retire operator funds before the cut")
                out[kind.value] = amount
        return {"retired": out}

    # ------------------------------------------------------------------ S2 snapshot
    def snapshot(self, bounds: dict[str, Any] | None = None) -> dict[str, Any]:
        conn = self.w.owner
        conn.rollback()
        comp: dict[str, Any] = {}
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            if bounds is None:
                maxp = conn.execute("SELECT id FROM yapbet.posting ORDER BY id DESC LIMIT 1").fetchone()[0]  # type: ignore[index]
                maxa = conn.execute("SELECT max(seq) FROM yapbet.audit_event").fetchone()[0]  # type: ignore[index]
            else:  # S11: the same row sets as at S2 (the closing postings and later audit events are additive)
                maxp, maxa = UUID(bounds["max_posting_id"]), bounds["max_audit_seq"]
            tables = [r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='yapbet' AND table_type='BASE TABLE' ORDER BY 1").fetchall()]
            for tname in tables:
                if tname in EXCLUDED:
                    continue
                where, frm = "", f"yapbet.{tname} x"
                params: tuple[Any, ...] = ()
                if tname == "posting":
                    where, params = "WHERE x.id <= %s", (maxp,)
                elif tname == "entry":
                    frm, where, params = "yapbet.entry x JOIN yapbet.posting p ON p.id = x.posting_id", "WHERE p.id <= %s", (maxp,)
                elif tname == "ledger_account":
                    where = "WHERE x.kind NOT IN ('ISSUANCE','CHAIN_RESERVE','OPERATOR_EQUITY','GRANT_BUDGET','OPERATOR_FEES','NETWORK_FEES')"
                elif tname == "audit_event":
                    where, params = "WHERE x.seq <= %s", (maxa,)
                n, h = conn.execute(f"SELECT count(*), encode(sha256(convert_to(coalesce(string_agg(x::text, E'\\n' ORDER BY x::text), ''), 'UTF8')), 'hex') FROM {frm} {where}", params).fetchone()  # type: ignore[misc,arg-type]
                comp[tname] = [int(n), h]
            heads = conn.execute("SELECT community_id::text, idx, encode(entry_hash,'hex') FROM yapbet.signed_head h WHERE idx = (SELECT max(idx) FROM yapbet.signed_head WHERE community_id = h.community_id) ORDER BY 1").fetchall()
            logs = conn.execute("SELECT community_id::text, max(idx), count(*) FROM yapbet.log_entry GROUP BY 1 ORDER BY 1").fetchall()
            audit = conn.execute("SELECT seq, encode(entry_hash,'hex') FROM yapbet.audit_event WHERE seq <= %s ORDER BY seq DESC LIMIT 1", (maxa,)).fetchone()
            ids = conn.execute("SELECT (SELECT count(*) FROM yapbet.posting WHERE id <= %s), (SELECT count(*) FROM yapbet.entry WHERE posting_id <= %s)", (maxp, maxp)).fetchone()
        snap = {"tables": comp, "heads": [list(map(str, r)) for r in heads], "log_tails": [list(map(str, r)) for r in logs],
                "audit_head": [str(audit[0]), audit[1]] if audit else None, "max_posting_id": str(maxp), "max_audit_seq": maxa,
                "counts": [int(ids[0]), int(ids[1])] if ids else None}  # fmt: skip
        snap["snapshot_hash"] = sha(canon(snap)).hex()
        return snap

    def s2_snapshot(self) -> dict[str, Any]:
        snap = self.snapshot()
        dump = subprocess.run(["docker", "exec", PG_CONTAINER, "pg_dump", "-Fc", "-U", "postgres", "-d", self.dbname], capture_output=True, timeout=300, check=True).stdout
        path = self.o.outdir / f"{self.dbname}-pre-cut.dump"
        path.write_bytes(dump)
        snap["backup"] = {"path": str(path), "sha256": hashlib.sha256(dump).hexdigest(), "bytes": len(dump)}
        return snap

    # ------------------------------------------------------------------ S3 manifest draft, S4 chain bring-up
    def s3_manifest_draft(self, snap: dict[str, Any]) -> dict[str, Any]:
        liab = self.liability()
        n = liab["N_if_retire"] if self.o.option == "retire" else liab["N_if_fund_all"]
        assert n == liab["issuance"], (n, liab)
        return {"liability": liab, "N": n}

    def s4_chain(self) -> dict[str, Any]:
        ident = self.tools("ident")
        keys = {r: self.tools("newkey", "--name", f"mig{self.mid.hex[:6]}{r}")["address"] for r in ("hot", "cold", "anchor")}
        return {"ident": {k: v for k, v in ident.items() if k != "addresses"}, "reserve": keys,
                "senders": {s: ident["addresses"][s] for s in self.o.senders}}

    def split(self, n: int) -> list[tuple[str, int]]:
        k = len(self.o.senders)
        parts = [n // k] * k
        parts[-1] += n - sum(parts)
        return list(zip(self.o.senders, parts, strict=True))

    def draft(self, snap: dict[str, Any], lia: dict[str, Any], chain: dict[str, Any]) -> dict[str, Any]:
        mode = self.sql("SELECT economy_id::text FROM yapbet.deployment_mode_event WHERE kind='INIT'")[0][0]
        return {"schema": "poc.migration-manifest/0 (EXPERIMENTAL, not a canonical record)", "migration_id": str(self.mid), "economy_id": mode,
                "transition": ["STANDALONE", "YAPCHAIN_BACKED"], "option": self.o.option, "snapshot_hash": snap["snapshot_hash"],
                "backup_sha256": snap["backup"]["sha256"], "liability": lia["liability"], "N": lia["N"],
                "chain": chain["ident"], "reserve": chain["reserve"], "funding_plan": self.split(lia["N"]), "funding_senders": chain["senders"],
                "heads": snap["heads"], "audit_head": snap["audit_head"], "tool": "poc/migrate.py", "assumptions": "D1..D10 recommended defaults"}  # fmt: skip

    # ------------------------------------------------------------------ S5 funding, S6 observation
    def s5_fund(self, draft: dict[str, Any], dh: bytes) -> dict[str, Any]:
        memo = ("YM1:" + dh.hex()).encode().hex()  # text memo: the pinned CLI signs text memos only (PoC finding)
        hot = draft["reserve"]["hot"]
        sent = []
        for i, (sender, amount) in enumerate(draft["funding_plan"]):
            name = f"S5_send_{i}"
            done = self.jdone(name)
            if done is not None:
                sent.append(done[1]); continue
            # recovery: a STARTED without DONE may already be on chain; scan by memo, sender and amount
            self.jwrite(name, "STARTED", dh)
            self.crash(f"mid:{name}")
            amt = amount - (self.o.underfund_by if i == 0 else 0)
            found = self._scan(hot, memo, draft["funding_senders"][sender], amt)
            if found is None:
                tx = self.tools("send", "--sender", sender, "--to", hot, "--amount", str(amt), "--memo", memo)
                found = {"yap_tx_id": tx["yap_tx_id"], "sender": sender, "amount": amt}
            self.crash(f"after:{name}")
            self.jwrite(name, "DONE", dh, found)
            sent.append(found)
        return {"sent": sent, "memo": memo}

    def _scan(self, hot: str, memo: str, sender_addr: str, amount: int) -> dict[str, Any] | None:
        bal = self.tools("balance", "--to", hot)
        if not bal["exists"]:
            return None
        res = self.tools("scan", "--hot", hot, "--from-height", "1")
        for t in res["txs"]:
            if t["memo"] == memo and t["sender"] == sender_addr and t["amount"] == amount:
                return {"yap_tx_id": t["yap_tx_id"], "sender": "recovered", "amount": amount}
        return None

    def s6_observe(self, draft: dict[str, Any], sent: dict[str, Any]) -> dict[str, Any]:
        hot, obs = draft["reserve"]["hot"], []
        for s in sent["sent"]:
            o = self.tools("observe", "--tx", s["yap_tx_id"], "--hot", hot)
            if not o.get("verified"):
                raise Refused(f"funding {s['yap_tx_id']} not verified: {o}")
            t = o["tx"]
            if not (o["second_node_confirmed"] and o["finality_margin"] >= 2 and t["recipient"] == hot and t["op"] == "TRANSFER"
                    and t["memo"] == sent["memo"] and o["chain_id"] == draft["chain"]["chain_id"] and o["genesis_hash"] == draft["chain"]["genesis_hash"]):
                raise Refused(f"funding {s['yap_tx_id']} fails verification: {o}")
            obs.append(o)
        total = sum(o["tx"]["amount"] for o in obs)
        head_balance = self.tools("balance", "--to", hot)["balance"]
        if total != draft["N"]:
            raise Refused(f"funded {total} yip, manifest needs {draft['N']} (under/over-funding)")
        if head_balance != total:
            raise Refused(f"reserve address holds {head_balance}, listed funding is {total}")
        return {"txs": [o["tx"] for o in obs], "total": total, "head_balance": head_balance}

    # ------------------------------------------------------------------ S7/S8
    def s7_manifest(self, draft: dict[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
        final = {**draft, "funding_txs": obs["txs"], "funded_total": obs["total"]}
        h = sha(canon(final))
        sig = self.w.signer.sign_hash(h)
        path = self.o.outdir / f"{self.dbname}-manifest.json"
        path.write_text(json.dumps({"manifest": final, "manifest_hash": h.hex(), "signer_key_id": self.w.signer.key_id, "signature": sig}, indent=1, default=str))
        self.jwrite("FUNDING_VERIFIED", "DONE", h, {"manifest_hash": h.hex()})
        return {"manifest_hash": h.hex(), "path": str(path), "final": final}

    # ------------------------------------------------------------------ S9 the cut (one owner transaction)
    def s9_cut(self, man: dict[str, Any]) -> dict[str, Any]:
        final, mh = man["final"], bytes.fromhex(man["manifest_hash"])
        if self.sql("SELECT 1 FROM yapbet.deployment_mode_event WHERE kind='MIGRATION'"):
            return {"already": True}
        conn = self.w.owner
        txs = final["funding_txs"]
        res: dict[str, Any] = {}
        with conn.transaction():
            seq = conn.execute(
                "INSERT INTO yapbet.deployment_mode_event (kind, from_mode, to_mode, economy_id, manifest_hash, snapshot_hash, funded_total) VALUES ('MIGRATION','STANDALONE','YAPCHAIN_BACKED',%s,%s,%s,%s) RETURNING seq",
                (final["economy_id"], mh, bytes.fromhex(final["snapshot_hash"]), final["funded_total"])).fetchone()[0]  # type: ignore[index]
            c = final["chain"]
            register_network(conn, NetworkSpec(c["chain_id"], bytes.fromhex(c["genesis_hash"]), c["protocol_version"], c["min_fee"], c["account_creation_fee"],
                                               c["max_memo_bytes"], c["max_tx_ttl_ms"], 100 * YAP, min(t["height"] for t in txs) - 1))  # fmt: skip
            for role in ("hot", "cold", "anchor"):
                register_reserve_address(conn, final["reserve"][role], role.upper(), nonce_baseline=0)
            self.crash("S9:after-register")
            tx = Tx(conn, LockTracker(strict=False))
            iss, cr = create_account(tx, AccountKind.ISSUANCE), create_account(tx, AccountKind.CHAIN_RESERVE)
            for t in txs:
                conn.execute("""INSERT INTO yapbet.chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce, memo, second_node_confirmed_at)
                                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, clock_timestamp())""",
                             (bytes.fromhex(t["yap_tx_id"]), bytes.fromhex(t["cometbft_tx_hash"]), t["height"], t["index"], t["block_time_ms"], t["op"], t["sender"], t["recipient"], t["amount"], t["fee"], t["nonce"], bytes.fromhex(t["memo"])))
                conn.execute("INSERT INTO yapbet.migration_funding_tx (yap_tx_id, mode_event_seq, amount) VALUES (%s,%s,%s)", (bytes.fromhex(t["yap_tx_id"]), seq, t["amount"]))
            self.crash("S9:after-chain-rows")
            lock_accounts(tx, (iss, cr))
            for t in txs:
                post(tx, PostingKind.MIGRATION_FUNDING, f"migration:{final['economy_id']}:fund:{t['yap_tx_id']}", [Entry(cr, -t["amount"]), Entry(iss, t["amount"])],
                     yap_tx_id=bytes.fromhex(t["yap_tx_id"]), actor_user_id=self.op, reason=f"migration {self.mid}: fund the issuance balance with real YAP")  # fmt: skip
            events.append(tx, actor_kind="STAFF", actor_id=self.op, action="DEPLOYMENT_MODE_MIGRATED", target_type="migration", target_id=self.mid,
                          reason=f"manifest {man['manifest_hash']}", details={"manifest_hash": man["manifest_hash"], "from": "STANDALONE", "to": "YAPCHAIN_BACKED"})  # fmt: skip
            self.crash("S9:before-commit")
            res["seq"] = seq
        self.crash("S9:after-commit")
        return res

    # ------------------------------------------------------------------ S10..S12
    def s10_reconcile(self, tries: int = 6) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for i in range(tries):
            out.setdefault("watch", []).append(self.tools("watch", *self.gw()))
            self.tools("tick")
            time.sleep(1.2)
            out["watch"].append(self.tools("watch", *self.gw()))
            rec = self.tools("reconcile", *self.gw())
            out["reconcile"] = rec
            if rec["result"] == "PASS":
                return out
            time.sleep(1)
        raise Refused(f"no RESERVE PASS: {out}")

    def s11_verify(self, snap: dict[str, Any]) -> dict[str, Any]:
        after = self.snapshot(snap)
        diff = [k for k in snap["tables"] if snap["tables"][k] != after["tables"].get(k)]
        fails = pinv.run(self.w.owner, "BACKED")
        rec = self._verify_receipts()
        return {"tables_compared": len(snap["tables"]), "tables_differing": diff, "heads_equal": snap["heads"] == after["heads"], "log_tails_equal": snap["log_tails"] == after["log_tails"],
                "audit_prefix_hash_equal": snap["tables"].get("audit_event") == after["tables"].get("audit_event"), "backed_invariant_failures": fails,
                "backed_checks_run": pinv.ran(self.w.owner, "BACKED"), "receipts": rec, "snapshot_hash_before": snap["snapshot_hash"], "snapshot_hash_after": after["snapshot_hash"]}

    def _verify_receipts(self) -> dict[str, Any]:
        from yapbet_canonical import parse_canonical_value, record_hash, verify_record_signature
        keys = {r[0]: bytes(r[1]) for r in self.sql("SELECT key_id, public_key FROM yapbet.signing_key")}
        ok = bad = 0
        for kid, body, sig in self.sql("SELECT key_id, body, signature FROM yapbet.receipt"):
            rec = parse_canonical_value(bytes(body))
            if verify_record_signature(keys[kid], kid, bytes(sig).hex(), record_hash(rec)):  # type: ignore[arg-type]
                ok += 1
            else:
                bad += 1
        return {"market_challenge_receipts_ok": ok, "bad": bad}

    def s12_resume(self) -> dict[str, Any]:
        order = []
        for flag in (flags.FreezeFlag.SETTLEMENT_FROZEN, flags.FreezeFlag.EXPOSURE_FROZEN):
            with self.w.tx() as tx:
                flags.lift(tx, flag, actor_user_id=self.op, reason="reserve PASS after the migration cut")
            order.append(flag.value)
        return {"lifted": order, "still_frozen": [r[0] for r in self.sql("SELECT name FROM yapbet.system_flag WHERE active")]}

    # ------------------------------------------------------------------ the whole procedure
    def run(self, *, until: str = "S12") -> dict[str, Any]:
        R: dict[str, Any] = {"timing": self.timing}
        t_total = time.perf_counter()
        if not self.sql("SELECT 1 FROM yapbet.migration_journal WHERE step='RUN'"):
            self.jwrite("RUN", "STARTED", None, {"option": self.o.option})
        migrated = bool(self.sql("SELECT 1 FROM yapbet.deployment_mode_event WHERE kind='MIGRATION'"))
        R["S0"] = {"ok": True, "skipped": "already migrated"} if migrated else self.preflight()
        if not R["S0"]["ok"]:
            raise Refused(f"preflight failed: {json.dumps({k: v for k, v in R['S0'].items() if isinstance(v, dict) and not v.get('ok', True)}, default=str)[:800]}")
        R["S1"] = self.step("S1_freeze", self.s1_freeze)
        R["S1b"] = self.step("S1b_retire", self.s1b_retire)
        snap = R["S2"] = self.step("S2_snapshot", self.s2_snapshot)
        # the snapshot is re-taken by S2 on resume only if its journal row is missing; S3 compares with the recorded one
        lia = R["S3"] = self.step("S3_liability", lambda: self.s3_manifest_draft(snap), inputs=bytes.fromhex(snap["snapshot_hash"]))
        chain = R["S4"] = self.step("S4_chain", self.s4_chain, inputs=bytes.fromhex(snap["snapshot_hash"]))
        draft = self.draft(snap, lia, chain)
        dh = sha(canon(draft))
        sent = R["S5"] = self.step("S5_fund", lambda: self.s5_fund(draft, dh), inputs=dh)
        obs = R["S6"] = self.step("S6_observe", lambda: self.s6_observe(draft, sent), inputs=dh)
        man = R["S7"] = self.step("S7_manifest", lambda: self.s7_manifest(draft, obs), inputs=dh)
        self.step("S8_approval", lambda: {"approved_by": self.o.approver}, inputs=bytes.fromhex(man["manifest_hash"]))
        if until == "S8":
            return R
        R["S9"] = self.step("S9_cut", lambda: self.s9_cut(man), inputs=bytes.fromhex(man["manifest_hash"]))
        R["S10"] = self.step("S10_reconcile", self.s10_reconcile, inputs=bytes.fromhex(man["manifest_hash"]))
        R["S11"] = self.step("S11_verify", lambda: self.s11_verify(snap), inputs=bytes.fromhex(man["manifest_hash"]))
        if until == "S11":
            return R
        R["S12"] = self.step("S12_resume", self.s12_resume, inputs=bytes.fromhex(man["manifest_hash"]))
        R["total_seconds"] = time.perf_counter() - t_total
        return R

    # ------------------------------------------------------------------ abort before the point of no return
    def abort(self) -> dict[str, Any]:
        if self.sql("SELECT 1 FROM yapbet.deployment_mode_event WHERE kind='MIGRATION'"):
            raise Refused("after the point of no return there is no abort")
        self.jwrite("ABORT", "ABORTED", None, {})
        out = []
        for flag in flags.ALL_FLAGS:
            # STANDALONE lift (design 2.5): no RESERVE run exists, so the PoC stand-in clears MANUAL migration freezes as owner
            self.w.owner.execute("UPDATE yapbet.system_flag SET active = false WHERE name = %s AND cause = 'MANUAL' AND reason LIKE 'MIGRATION%%'", (flag.value,))
            out.append(flag.value)
        return {"lifted": out, "still_frozen": [r[0] for r in self.sql("SELECT name FROM yapbet.system_flag WHERE active")]}
