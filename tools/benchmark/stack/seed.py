"""Seed the benchmark database (init container only; test-only funding path, NOT a production flow).

Creates the clock objects, the chain network + reserve and the singleton ledger accounts, then ``BENCH_USERS`` members
with a credited deposit each (the M1.2 test path of ``tests/support/factories.py``) and communities of
``BENCH_COMMUNITY_SIZE`` members (the stand-in of ``tests/markets/world.py::World.community``): community, policy v1,
memberships, member ids and the signed community-log entries. Writes ``/state/seed.json`` for the load generator.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4, uuid7

import psycopg
from yapbet_canonical import build_record

from tests.support import factories as f
from tests.support.testdb import TEST_CLOCK_SQL  # noqa: F401  (imported only to fail fast if the file moved)
from yapbet.config import load_settings
from yapbet.db.pool import open_pool
from yapbet.db.tx import transaction
from yapbet.evidence import ids, log
from yapbet.evidence.log_signing import load_signer, register_public_key
from yapbet.ledger.accounts import bootstrap_singletons

YAP = 1_000_000
N_USERS = int(os.environ.get("BENCH_USERS", "120"))
COMMUNITY_SIZE = int(os.environ.get("BENCH_COMMUNITY_SIZE", "20"))
FUND = int(os.environ.get("BENCH_FUND_YAP", "10000")) * YAP
DISPUTE_WINDOW_S = int(os.environ.get("BENCH_DISPUTE_WINDOW_S", "86400"))


def iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def main() -> None:
    settings = load_settings()
    assert settings.migrate_db and settings.app_db and settings.member_id_key and settings.log_signing_key_file
    signer = load_signer(settings.log_signing_key_file, strict=False)
    owner = psycopg.connect(settings.migrate_db.conninfo(), autocommit=True)
    owner.execute("SET search_path = yapbet")
    owner.execute(TEST_CLOCK_SQL)  # test_clock + the replacement yb_now() (an owner-role script, as testdb.py does)
    register_public_key(owner, signer)
    reserve = f.setup_chain(owner)
    pool = open_pool(settings.app_db, max_size=4, wait=True)
    with transaction(pool, strict_lock_order=True) as tx:
        bootstrap_singletons(tx)

    users: list[dict[str, str]] = []
    for i in range(N_USERS):
        with transaction(pool, strict_lock_order=True) as tx:
            uid = uuid4()
            email = f"bench-{i:04d}@bench.invalid"
            tx.execute(
                """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                         terms_version, terms_accepted_at)
                   VALUES (%s, %s, %s, 'en', 'ACTIVE', now(), 18, '2026-12', now())""",
                (uid, email, f"Bench {i:04d}"),
            )
            f.credit_member_deposit(tx, owner, reserve, uid, FUND)
        users.append({"email": email, "user_id": str(uid)})

    communities: list[dict[str, object]] = []
    key = settings.member_id_key
    for start in range(0, N_USERS, COMMUNITY_SIZE):
        idx = list(range(start, min(start + COMMUNITY_SIZE, N_USERS)))
        cid = uuid7()
        with transaction(pool, strict_lock_order=True) as tx:
            now: datetime = tx.now()
            tx.execute(
                """INSERT INTO community (id, name, house_rules, language, created_by_user_id, created_at)
                   VALUES (%s, %s, %s, 'en', %s, %s)""",
                (cid, f"Bench community {len(communities)}", json.dumps(["Be kind"]), users[idx[0]]["user_id"], now),
            )
            tx.execute(
                """INSERT INTO community_policy (community_id, version, min_stake, stake_cap, dispute_window_s,
                          resolver_may_predict, challenges_enabled, created_by_user_id, created_at)
                   VALUES (%s, 1, %s, %s, %s, false, true, %s, %s)""",
                (cid, YAP, 1000 * YAP, DISPUTE_WINDOW_S, users[idx[0]]["user_id"], now),
            )
            policy_record = build_record(
                "yapbet.policy/1", community_id=str(cid), policy_version="1", min_stake=str(YAP),
                stake_cap=str(1000 * YAP), dispute_window_seconds=str(DISPUTE_WINDOW_S), resolver_may_predict=False,
                subject_may_predict=False, default_visibility="OPEN", members_may_invite=False,
                challenges_enabled=True, member_markets_allowed=True, effective_at=iso(now),
            )
            member_ids: dict[int, str] = {}
            for n, i in enumerate(idx):
                uid = UUID(users[i]["user_id"])
                role = "OWNER" if n == 0 else "MEMBER"
                tx.execute(
                    "INSERT INTO membership (community_id, user_id, role, status, joined_at) "
                    "VALUES (%s, %s, %s, 'ACTIVE', %s)", (cid, uid, role, now))
                c = ids.cmid(key, cid, uid)
                member_ids[i] = c
                tx.execute(
                    "INSERT INTO membership_cmid (community_id, user_id, key_version, cmid, created_at) "
                    "VALUES (%s, %s, 1, %s, %s)", (cid, uid, c, now))
                if n == 0:
                    log.append(tx, signer, community_id=cid, entry_type="COMMUNITY_CREATED", source_id=cid,
                               payload={"owner": c, "operator_id": settings.operator_id, "key_id": signer.key_id,
                                        "policy": policy_record})
                log.append(tx, signer, community_id=cid, entry_type="MEMBER_JOINED", source_id=uuid7(),
                           payload={"member": c, "role": role, "invitation_id": None})
        # the API's member id (resolution.common.member_id) is what request bodies carry
        from yapbet.resolution.common import member_id  # noqa: PLC0415

        for i in idx:
            users[i]["community_id"] = str(cid)
            users[i]["member_id"] = str(member_id(key, cid, UUID(users[i]["user_id"])))
        communities.append({"id": str(cid), "members": idx})
    Path("/state/seed.json").write_text(json.dumps({"users": users, "communities": communities,
                                                    "dispute_window_s": DISPUTE_WINDOW_S}))
    pool.close()
    owner.close()
    print(f"seed: {N_USERS} users, {len(communities)} communities")


if __name__ == "__main__":
    main()
