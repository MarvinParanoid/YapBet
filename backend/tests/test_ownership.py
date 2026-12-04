"""Table ownership (database-design.md §2; M1.2 contract §2, §12): only the owning module writes a table.

A static check over the SQL text in ``src/yapbet``: every ``INSERT INTO`` / ``UPDATE`` / ``DELETE FROM`` names a
table, and the file must lie under one of that table's owner paths. Chain tables are written only by the gateway
process (role ``yapbet_gateway``), never by the backend. A new table write needs an entry here, which is a change to
the contract (request it from the coordinator; contract §12).
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "yapbet"
WRITE = re.compile(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(?:yapbet\.)?([a-z_]+)\b")

# table -> path prefixes (relative to src/yapbet) whose files may write it
OWNERS: dict[str, tuple[str, ...]] = {
    # M1.1 platform
    "audit_event": ("audit/",),
    "outbox_message": ("notifications/",),
    "idempotency_record": ("platform/idempotency.py",),
    "job": ("platform/jobs.py",),
    "job_item_failure": ("platform/jobs.py",),
    "worker_heartbeat": ("platform/heartbeat.py",),
    "test_effect": ("platform/testing.py",),
    # identity (M1.3, stream E; sessions.py is the shared M1.3 foundation): the test-only principal row of the test
    # endpoint and the test-mode driver of the M1.2 real-chain acceptance (cli/e2e_driver.py) stay as exceptions
    "app_user": ("identity/", "platform/testing.py", "cli/e2e_driver.py", "challenges/preferences.py"),
    "staff_grant": ("identity/", "cli/e2e_driver.py"),
    "login_request": ("identity/",),
    "user_session": ("identity/",),
    # M1.5 stream A (contracts §2.2 assigns these to identity/; added by change request CR-A1)
    "passkey_credential": ("identity/",),
    "webauthn_challenge": ("identity/",),
    "ip_hash_key": ("identity/",),
    "rate_counter": ("platform/limits.py",),  # M1.5: the shared primitive (moved from identity/limits.py)
    # communities (M1.3, stream E)
    "community": ("communities/", "cli/e2e_driver.py"),
    "community_policy": ("communities/", "cli/e2e_driver.py"),
    "membership": ("communities/", "cli/e2e_driver.py"),
    "membership_cmid": ("communities/",),
    "invitation": ("communities/",),
    "invitation_use": ("communities/",),
    # markets (M1.3 stream F; M1.6 split, M1.6 contracts §2.2): the market row by the core and the streams' modules;
    # every other market table by exactly the module of its stream
    "market": ("markets/", "cli/e2e_driver.py"),
    "market_rules": ("markets/lifecycle.py",),  # A: rules v1 at opening, clarifications
    "market_draft": ("markets/lifecycle.py", "markets/retention.py"),  # A (0009 g); retention deletes (I)
    "market_consent": ("markets/lifecycle.py", "markets/retention.py"),  # A (0009 g); retention deletes (I)
    "review_request": (
        "markets/review_requests.py",
        "markets/retention.py",
        "challenges/review.py",
    ),  # A (D67); retention deletes (I)
    "market_influence_declaration": ("markets/declarations.py",),  # A (D76, 0009 i)
    "market_pseudonym": ("markets/pseudonyms.py", "cli/e2e_driver.py"),  # S0 primitive (0009 a)
    "market_exclusion": ("markets/exclusions.py",),  # A (PF-01/PF-02, 0013)
    "market_position": ("markets/predictions.py", "cli/e2e_driver.py"),  # B
    "prediction": ("markets/predictions.py", "cli/e2e_driver.py"),  # B
    "forecast_revision": ("markets/predictions.py", "markets/forecasts.py"),  # B
    "forecast_score": ("markets/forecasts.py",),  # B (D73)
    "private_leaf": ("evidence/private_leaves.py",),  # S0 primitive (B calls it)
    "market_commitment_secret": ("evidence/private_leaves.py",),  # S0 primitive (0009 b)
    "market_published_aggregate": ("markets/aggregates.py",),  # C (0009 d)
    "market_comment": ("markets/comments.py",),  # C
    "moderation_action": (
        "markets/comments.py",
        "markets/review_requests.py",
        "challenges/review.py",
        "moderation/reports.py",
        "moderation/removals.py",  # M1.8 B: staffRemoveMarket / staffRemoveChallenge (contracts §2.2, §2.4)
    ),  # C hideComment, A review decisions; M1.8 C: staff report decisions and comment/evidence removals
    "hidden_content": (
        "markets/comments.py",
        "moderation/reports.py",
        "moderation/removals.py",
    ),  # C hideComment; M1.8 C staff hides; M1.8 B removals
    # M1.8 stream C (contracts §2.2): the report workflow and the in-app inbox
    "report": ("moderation/reports.py",),
    "notification": ("notifications/inbox.py",),
    "challenge": ("challenges/", "cli/e2e_driver.py"),
    "challenge_cancel_consent": ("challenges/",),
    # resolution (M1.3, stream F): proposals, evidence, disputes for markets and challenges
    "resolution": ("resolution/",),
    "evidence_item": ("resolution/",),
    # M1.7 (contracts §2.2): H15 closes a dispute without a verdict in challenges/core.py; stream C writes the
    # challenge disputes, claims and verdicts (H12, H14) in challenges/disputes.py
    "dispute": ("resolution/", "challenges/core.py", "challenges/disputes.py"),
    # M1.8 stream A (contracts §2.4): M13 (joining a market dispute) appends the further claim in
    # markets/resolution_slice.py; the frozen proposals.py has only the first-claim primitive
    "dispute_claim": ("resolution/", "challenges/disputes.py", "markets/resolution_slice.py"),
    "dispute_reviewer_claim": ("resolution/",),
    "challenge_decider_nomination": ("resolution/",),
    "dispute_vote": ("resolution/",),
    "dispute_verdict": ("resolution/", "challenges/disputes.py"),
    # M1.7 stream A (contracts §2.2): held challenges are approved by challenges/review.py; blocks and the "accept
    # challenges" switch are written by challenges/preferences.py
    "challenge_block": ("challenges/preferences.py",),
    # evidence log (M1.3): the shared append primitive (log.py), receipts (stream F), the signing-key row (owner-role
    # admin step in log_signing.py)
    "log_head": ("evidence/log.py",),
    "log_entry": ("evidence/log.py",),
    "signed_head": ("evidence/log.py",),
    "receipt": ("evidence/receipts.py",),
    # M1.5 foundation (revision 0008): account receipts through the shared primitive (B grant receipts, C deposit
    # and withdrawal receipts call it); the grant e-mail exclusion is written by stream A (email change; deletion M1.9)
    "account_receipt": ("evidence/account_receipts.py",),
    "grant_email_exclusion": ("identity/", "evidence/grant_email.py"),
    "grant_email_provisional": ("identity/", "evidence/grant_email.py"),  # M1.6 (0009 f, D75): retention in identity/
    "signing_key": ("evidence/log_signing.py",),
    # ledger — Agent A (posting.py: shared primitive)
    "ledger_account": ("ledger/",),
    "posting": ("ledger/posting.py",),
    "entry": ("ledger/posting.py",),
    "correction": ("ledger/",),
    "settlement": ("ledger/",),  # M1.3: stream F writes them in ledger/settlement.py (settle(), M1.3 contract §7)
    "settlement_line": ("ledger/",),
    "invariant_check_run": ("ledger/",),  # kind INVARIANT only (trigger)
    # M1.2 change request (Agent A): welcome grants and their policy versions (grants.py, GR-1…GR-4)
    "welcome_grant": ("ledger/grants.py",),
    "grant_policy": ("ledger/grants.py",),
    # transfers — Agent B: withdrawals, withdrawal addresses, obligations
    "withdrawal": ("transfers/withdrawals/",),
    "withdrawal_address": ("transfers/withdrawals/",),
    "chain_obligation": ("transfers/obligations.py",),
    # transfers — Agent C: deposits, deposit codes, network/reserve bootstrap (owner role); freezes
    "deposit": ("transfers/deposits/",),
    "deposit_code": ("transfers/deposits/",),
    "chain_network": ("transfers/chain_setup.py",),
    "reserve_address": ("transfers/chain_setup.py",),
    "system_flag": ("freeze/",),
    # Stream B (Standalone alpha): the one mode record, written by `yapbet-admin init-mode` (owner role)
    "deployment_mode_event": ("ledger/mode_init.py",),
}

# M1.9 DR-01 (operator erasure and export, communities/member_data.py): the one module that tombstones an account across
# the owners' tables, as the operator (audited); every other writer stays with its owner
_DR01 = "communities/member_data.py"
for _table in ("deposit_code", "user_session", "passkey_credential", "challenge_block", "app_user", "notification",
               "outbox_message", "login_request", "review_request", "market_comment"):  # fmt: skip
    OWNERS[_table] = (*OWNERS[_table], _DR01)
OWNERS["deletion_journal"] = (_DR01,)
# Written only by the gateway process (role yapbet_gateway): never by the backend.
GATEWAY_ONLY = frozenset({"chain_tx", "chain_intent", "chain_intent_attempt"})


def writes() -> list[tuple[str, str]]:
    out = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        out.extend((rel, table) for table in WRITE.findall(path.read_text(encoding="utf-8")))
    return out


def test_every_table_write_is_in_its_owner_module() -> None:
    found = writes()
    assert found, "the scan found no SQL writes"
    problems = []
    for rel, table in found:
        if table in GATEWAY_ONLY:
            problems.append(f"{rel}: writes gateway table {table}")
        elif table not in OWNERS:
            problems.append(f"{rel}: writes {table}, which has no owner (M1.2 contract §2, M1.3 contract §2)")
        elif not rel.startswith(OWNERS[table]):
            problems.append(f"{rel}: writes {table}, owned by {OWNERS[table]}")
    assert problems == []


def test_scanner_sees_writes() -> None:
    assert WRITE.findall("INSERT INTO posting (id) ... UPDATE yapbet.chain_network SET ... DELETE FROM job") == [
        "posting",
        "chain_network",
        "job",
    ]
    assert WRITE.findall("SELECT ... FOR UPDATE SKIP LOCKED; ON CONFLICT DO UPDATE SET x = 1") == []
