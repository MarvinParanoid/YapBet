"""M1.3 integration (stream G) on real PostgreSQL 18: revision 0007, the shared-code changes and the worker wiring.

* 0007 a — a ``CORRECTION`` needs an active ``OPERATOR`` grant **in the database**: the app role cannot insert a
  correction (or its posting) for a creator or approver who is not an active operator, whatever the service does;
* 0007 b — the salts of the rules record, the challenge terms and the evidence/claim descriptors are stored, and the
  records re-presented from the rows hash to the commitments in the community log (canonical formats §8.1);
* 0007 c — deposit codes and chain observations follow the database clock (``yb_now()``, the test clock);
* the CSRF token is derived from the session token (``getSession`` returns the token the session was created with);
* the challenge/market settlement input commitments are the tagged hashes of canonical formats §5.6a/§5.8a;
* ``yapbet-worker`` runs ``advance_due`` (markets and challenges) with the application log-signing key.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid7

import psycopg
import pytest
from yapbet_canonical import (
    build_record,
    challenge_settlement_input_commitment,
    record_hash,
    settlement_input_commitment,
    tagged_hash,
)

from tests.challenges.test_f_challenges import accept, create, propose
from tests.markets.test_f_market_flows import create_market, predict
from tests.markets.test_f_market_flows import propose as propose_market
from tests.markets.world import YAP, World, make_world, market_body
from tests.support import factories as f
from tests.support import procs
from tests.support.testdb import TestDatabase
from yapbet.config import load_settings
from yapbet.db.tx import transaction
from yapbet.identity.sessions import AuthMethod, create_session, csrf_matches, csrf_token, resolve
from yapbet.resolution.common import fmt
from yapbet.transfers.deposits import codes, sealing
from yapbet.worker.main import Worker, advance_context

pytestmark = pytest.mark.db


@pytest.fixture
def world(db: TestDatabase, app_pool: Any) -> Iterator[World]:
    yield from make_world(db, app_pool)


def _log(w: World, cid: UUID, entry_type: str, source: str) -> tuple[dict[str, Any], bytes]:
    rows = w.rows(
        "SELECT payload, entry_hash FROM log_entry WHERE community_id = %s AND entry_type = %s AND source_id = %s",
        cid,
        entry_type,
        source,
    )
    assert len(rows) == 1, (entry_type, rows)
    return json.loads(bytes(rows[0][0])), bytes(rows[0][1])


# --- 0007 a: corrections only by an active OPERATOR ---------------------------------------------------------------


def _correction(app: psycopg.Connection[Any], creator: UUID, member: UUID, approver: UUID | None = None) -> UUID:
    cid = uuid7()
    app.execute(
        """INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, approved_by_user_id, t)
           VALUES (%s, %s, 5, 'a correction attempted directly in SQL', 'INC-G', %s, %s, yb_now())""",
        (cid, member, creator, approver),
    )
    return cid


def test_0007_app_role_cannot_record_a_correction_for_a_non_operator(db: TestDatabase) -> None:
    """Owner minor finding (§11.4.1): the database refuses what ``ledger/corrections.py`` would refuse, so a bug or a
    direct SQL path under the app role cannot create a correction for a member, a moderator or a revoked operator."""
    with db.app() as app:
        member, other = f.create_user(app), f.create_user(app)
        moderator, operator = f.create_staff(app, role="MODERATOR"), f.create_staff(app, role="OPERATOR")
        for creator, approver in ((member, None), (moderator, None), (operator, other)):  # last: member approves
            with pytest.raises(psycopg.errors.CheckViolation, match="active OPERATOR"), app.transaction():
                _correction(app, creator, member, approver)
        # an operator's correction row is accepted; after the grant is revoked its CORRECTION posting is refused
        with pytest.raises(psycopg.errors.CheckViolation, match="active OPERATOR"), app.transaction():
            corr = _correction(app, operator, member)
            app.execute("UPDATE staff_grant SET revoked_at = yb_now() WHERE user_id = %s", (operator,))
            app.execute(
                """INSERT INTO posting (id, kind, idempotency_key, t, correction_id, user_id)
                   VALUES (%s, 'CORRECTION', %s, yb_now(), %s, %s)""",
                (uuid7(), f"correction:{corr}", corr, member),
            )
        assert app.execute("SELECT count(*) FROM correction").fetchone() == (0,)
        assert app.execute("SELECT count(*) FROM posting WHERE kind = 'CORRECTION'").fetchone() == (0,)


# --- 0007 b: salts re-present the committed records ----------------------------------------------------------------


def test_0007_salts_re_present_rules_terms_and_evidence(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)
    dave = w.member("Dave")
    cid = w.community(alice, [bob, carol, dave])
    m = create_market(w, alice, cid, reviewer=dave)
    mid = m["market_id"]
    # rules (C1): the stored salt reproduces commitment_hash with the record's other fields
    (q, yes, src, created, commitment, salt, close_at, resolve_by, amb, pv) = w.rows(
        """SELECT r.question, r.yes_means, r.source_text, r.created_at, r.commitment_hash, r.salt, m.close_at,
                  m.resolve_by, m.ambiguity_rule, m.policy_version
             FROM market_rules r JOIN market m ON m.id = r.market_id WHERE r.market_id = %s""",
        mid,
    )[0]
    assert salt is not None and len(bytes(salt)) == 32
    pol = w.rows(
        """SELECT min_stake, stake_cap, dispute_window_s, resolver_may_predict, subject_may_predict
             FROM community_policy WHERE community_id = %s AND version = %s""",
        cid,
        pv,
    )[0]
    rules = build_record(
        "yapbet.rules/1", community_id=str(cid), market_id=mid, rules_version="1", creator=w.cmid(cid, alice),
        question=q, yes_means=yes, source=src, language="en", close_at=fmt(close_at), resolve_by=fmt(resolve_by),
        resolver=w.cmid(cid, alice), reviewer=w.cmid(cid, dave), ambiguity_rule=amb, visibility="OPEN", subject=None,
        subject_consented_at=None, resolver_may_predict=pol[3], subject_may_predict=pol[4], min_stake=str(pol[0]),
        stake_cap=str(pol[1]), dispute_window_seconds=str(pol[2]), policy_version=str(pv), opened_at=fmt(created),
        salt=bytes(salt).hex(),
    )  # fmt: skip
    assert record_hash(rules) == bytes(commitment)
    opened, _ = _log(w, cid, "MARKET_OPENED", mid)
    assert opened["rules_hash"] == bytes(commitment).hex()
    # evidence and claim descriptors (yapbet.evidence/1): stored salts reproduce the logged hashes
    assert predict(bob, mid, "YES", 3 * YAP).status_code == 201
    assert predict(carol, mid, "NO", 2 * YAP).status_code == 201
    w.advance_clock(21 * 60)
    w.run_worker()
    assert propose_market(alice, mid, "NO", note="Announced on the radio.").status_code == 201
    dispute = bob.post(f"/api/v1/markets/{mid}/disputes", {"ground": "WRONG_OUTCOME", "reason": "It was YES."})
    assert dispute.status_code == 201, dispute.text
    res_id = w.scalar("SELECT id FROM resolution WHERE market_id = %s", mid)
    proposed, _ = _log(w, cid, "RESOLUTION_PROPOSED", str(res_id))
    for (kind, note, created_at, dsalt), logged in zip(
        w.rows(
            """SELECT kind, note, created_at, descriptor_salt FROM evidence_item WHERE resolution_id = %s
                ORDER BY created_at, id""",
            res_id,
        ),
        proposed["evidence_hashes"],
        strict=True,
    ):
        rec = build_record(
            "yapbet.evidence/1", community_id=str(cid), item_type="MARKET", item_id=mid, kind=kind,
            content_sha256=hashlib.sha256(note.encode()).hexdigest(), media_type=None, added_by=w.cmid(cid, alice),
            added_at=fmt(created_at), salt=bytes(dsalt).hex(),
        )  # fmt: skip
        assert record_hash(rec).hex() == logged
    did = str(w.scalar("SELECT id FROM dispute WHERE market_id = %s", mid))
    opened_d, _ = _log(w, cid, "DISPUTE_OPENED", did)
    reason, t, csalt = w.rows("SELECT reason, t, claim_salt FROM dispute_claim WHERE dispute_id = %s", did)[0]
    claim = build_record(
        "yapbet.evidence/1", community_id=str(cid), item_type="MARKET", item_id=mid, kind="CLAIM",
        content_sha256=hashlib.sha256(reason.encode()).hexdigest(), media_type=None, added_by=w.cmid(cid, bob),
        added_at=fmt(t), salt=bytes(csalt).hex(),
    )  # fmt: skip
    assert record_hash(claim).hex() == opened_d["claim_hash"]
    # challenge terms (yapbet.challenge-terms/1)
    ch = create(w, bob, cid, carol, a=10 * YAP, c=20 * YAP)
    chid = ch["challenge_id"]
    row = w.rows(
        """SELECT claim, yes_means, source_text, proposer_side, a, c, accept_deadline, close_at, policy_version,
                  created_at, terms_salt FROM challenge WHERE id = %s""",
        chid,
    )[0]
    terms = build_record(
        "yapbet.challenge-terms/1", community_id=str(cid), challenge_id=chid, terms_version="1",
        proposer=w.cmid(cid, bob), opponent=w.cmid(cid, carol), arbiter=None, claim=row[0], yes_means=row[1],
        source=row[2], language="en", proposer_side=row[3], a=str(row[4]), c=str(row[5]),
        accept_deadline=fmt(row[6]), close_at=fmt(row[7]), dispute_window_seconds=str(pol[2]),
        policy_version=str(row[8]), created_at=fmt(row[9]), salt=bytes(row[10]).hex(),
    )  # fmt: skip
    created_entry, _ = _log(w, cid, "CHALLENGE_CREATED", chid)
    assert record_hash(terms).hex() == created_entry["terms_hash"]
    # salts are never in a log payload
    payloads = b"".join(bytes(r[0]) for r in w.rows("SELECT payload FROM log_entry WHERE community_id = %s", cid))
    for s in (salt, row[10], csalt):
        assert bytes(s).hex().encode() not in payloads


# --- settlement commitments (canonical formats §5.6a, §5.8a) --------------------------------------------------------


def test_settlement_input_commitments_are_the_tagged_hashes(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)
    cid = w.community(alice, [bob, carol])
    # challenge: terms_hash of CHALLENGE_CREATED ‖ entry_hash of CHALLENGE_OUTCOME_PROPOSED; output = payload_hash
    ch = create(w, bob, cid, carol, a=10 * YAP, c=20 * YAP)
    chid = ch["challenge_id"]
    assert accept(carol, chid, 10 * YAP, 5 * YAP).status_code == 200
    w.advance_clock(7200)
    w.run_worker()
    assert propose(bob, chid, "YES").status_code == 200
    assert carol.post(f"/api/v1/challenges/{chid}/confirmation").status_code == 200
    created_entry, _ = _log(w, cid, "CHALLENGE_CREATED", chid)
    res_id = w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", chid)
    _, proposal_entry = _log(w, cid, "CHALLENGE_OUTCOME_PROPOSED", str(res_id))
    settled_payload = bytes(
        w.scalar("SELECT payload FROM log_entry WHERE community_id = %s AND entry_type = 'CHALLENGE_SETTLED'", cid)
    )
    inp, out = w.rows("SELECT input_commitment, output_commitment FROM settlement WHERE challenge_id = %s", chid)[0]
    assert bytes(inp) == challenge_settlement_input_commitment(
        bytes.fromhex(created_entry["terms_hash"]), proposal_entry
    )
    assert bytes(inp) != hashlib.sha256(bytes.fromhex(created_entry["terms_hash"]) + proposal_entry).digest()
    assert bytes(out) == tagged_hash("YAPBET/v1/log-payload", settled_payload)
    # market: H("YAPBET/v1/settlement-input", C3 ‖ C4), output = C5 output_root
    m = create_market(w, alice, cid)
    mid = m["market_id"]
    assert predict(bob, mid, "YES", 3 * YAP).status_code == 201
    assert predict(carol, mid, "NO", 2 * YAP).status_code == 201
    w.advance_clock(21 * 60)
    w.run_worker()
    assert propose_market(alice, mid, "YES").status_code == 201
    w.advance_clock(86_401)
    w.run_worker()
    settled, _ = _log(w, cid, "MARKET_SETTLED", mid)
    c5 = settled["settlement"]
    inp, out = w.rows("SELECT input_commitment, output_commitment FROM settlement WHERE market_id = %s", mid)[0]
    expected = settlement_input_commitment(bytes.fromhex(c5["checkpoint_hash"]), bytes.fromhex(c5["resolution_hash"]))
    assert bytes(inp) == expected and bytes(out).hex() == c5["output_root"]


# --- 0007 c: deposit codes and chain observations on the database clock --------------------------------------------


def test_0007_deposit_code_times_follow_the_test_clock(db: TestDatabase, app_pool: Any) -> None:
    db.set_clock_offset(10 * 86_400)
    with transaction(app_pool, strict_lock_order=True) as tx:
        user = f.create_user(tx)
        code = codes.ensure_code(tx, user, sealer=sealing.from_settings(load_settings(db.env())))
        now = tx.now()
    assert abs((code.created_at - now).total_seconds()) < 5  # yb_now(), 10 days ahead of clock_timestamp()
    with db.owner() as owner:
        default = owner.execute(
            """SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d JOIN pg_attribute a
                 ON a.attrelid = d.adrelid AND a.attnum = d.adnum
                WHERE d.adrelid = 'yapbet.chain_tx'::regclass AND a.attname = 'observed_at'"""
        ).fetchone()
    assert default == ("yb_now()",)


# --- shared code: CSRF derived from the session token -------------------------------------------------------------


def test_csrf_token_is_derived_from_the_session_token(db: TestDatabase, app_pool: Any) -> None:
    settings = load_settings(db.env())
    key = settings.session_key
    with transaction(app_pool, strict_lock_order=True) as tx:
        user = f.create_user(tx)
        new = create_session(tx, key, user_id=user, auth_method=AuthMethod.EMAIL_CODE)
    assert csrf_token(key, new.token) == new.csrf_token
    with app_pool.connection() as conn:
        principal = resolve(conn, key, new.token)
    assert principal is not None and csrf_matches(key, principal, new.csrf_token)
    assert csrf_token(key, "not-a-token") is None
    other = csrf_token(bytes(32), new.token)
    assert other is not None and not csrf_matches(key, principal, other)
    with app_pool.connection() as conn:
        stored = conn.execute("SELECT csrf_token_hash FROM user_session WHERE id = %s", (new.session_id,)).fetchone()
    assert stored is not None and bytes(stored[0]) != new.csrf_token.encode()  # only its HMAC is stored


# --- the worker runs advance_due --------------------------------------------------------------------------------------


def test_worker_runs_advance_due_with_the_application_key(world: World) -> None:
    """The ``yapbet-worker`` step (not the test helper): closes and settles a due market and a due challenge."""
    w = world
    worker = Worker(w.settings, w.pool, None)
    assert worker.ctx is not None and worker.ctx.signer.key_id == w.signer.key_id
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)
    cid = w.community(alice, [bob, carol])
    resp = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid))
    mid = resp.json()["data"]["market_id"]
    assert predict(bob, mid, "YES", 3 * YAP).status_code == 201
    assert predict(carol, mid, "NO", 2 * YAP).status_code == 201
    ch = create(w, bob, cid, carol, a=10 * YAP, c=20 * YAP)
    assert accept(carol, ch["challenge_id"], 10 * YAP, 5 * YAP).status_code == 200
    assert worker.run_advance_due() == 0
    w.advance_clock(7200)
    assert worker.run_advance_due() == 2  # market OPEN → CLOSED, challenge ACCEPTED → CLOSED
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "CLOSED"
    assert propose_market(alice, mid, "YES").status_code == 201
    w.advance_clock(86_401)
    assert worker.run_advance_due() == 1  # window end → SETTLED (M12)
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"
    assert w.scalar("SELECT count(*) FROM posting WHERE market_id = %s AND kind = 'SETTLEMENT'", mid) == 1


def test_worker_without_keys_skips_advance_due(db: TestDatabase) -> None:
    env = db.env()
    env.pop("YAPBET_LOG_SIGNING_KEY_FILE")
    assert advance_context(load_settings(env)) is None


# --- operator CLI steps of the integrated scenario -----------------------------------------------------------------


def test_admin_publish_grant_policy_and_manual_freeze_need_an_operator(db: TestDatabase) -> None:
    """``yapbet-admin publish-grant-policy`` (a pause or a cap change is a new version, GR-1) and ``raise-freeze``
    (cause ``MANUAL``, lifted by ``lift-freeze``): both audited and refused (exit 3) for anyone but an operator."""
    env = db.env()
    with db.app() as app:
        member, operator = f.create_user(app), f.create_staff(app, role="OPERATOR")

    def admin(*args: str) -> Any:
        return procs.run("yapbet-admin", env, *args)

    refused = admin("publish-grant-policy", "--operator", str(member), "--paused")
    assert refused.returncode == 3, refused.stdout + refused.stderr
    ok = admin("publish-grant-policy", "--operator", str(operator), "--daily-cap", "1")
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout.strip().splitlines()[-1]) == {
        "version": "1", "grant_amount": "100000000", "daily_cap": "1", "per_inviter_cap": "20", "paused": False}  # fmt: skip
    paused = admin("publish-grant-policy", "--operator", str(operator), "--paused")
    assert json.loads(paused.stdout.strip().splitlines()[-1])["version"] == "2"
    reason = "operator pause for the integrated scenario"
    assert admin("raise-freeze", "--flag", "withdrawals_frozen", "--operator", str(member), "--reason", reason
                 ).returncode == 3  # fmt: skip
    raised = admin("raise-freeze", "--flag", "withdrawals_frozen", "--operator", str(operator), "--reason", reason)
    assert json.loads(raised.stdout.strip().splitlines()[-1]) == {
        "flag": "withdrawals_frozen", "active": True, "cause": "MANUAL"}  # fmt: skip
    with db.app() as app:
        actions = [r[0] for r in app.execute("SELECT action FROM audit_event ORDER BY seq").fetchall()]
    assert actions[-3:] == ["GRANT_POLICY_PUBLISHED", "GRANT_POLICY_PUBLISHED", "FREEZE_RAISED"]
