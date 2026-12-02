"""Community settings and closure: ``updateCommunity`` (name, description, house rules, locale, policy versions) and
``closeCommunity`` (M1.5 contracts §3, §8 DEC-2; REQ-C7, REQ-C8; auth §7.2 rows 3, 4, 12; api.md OC-1, OC-2; owner
decision D60).

Both run in the caller's transaction and take the community row ``FOR UPDATE`` first (state machines §8.1 step 1);
``If-Match`` is compared under that lock (``412 VERSION_CONFLICT``), so two admins can never both apply a change made
against the same version. A policy change appends a new ``community_policy`` version and moves
``community.current_policy_version``; markets and challenges read the version in force under their ``FOR SHARE`` lock
of the same row, so an item records exactly one version that existed at its creation (T-CONC-07).

Closure (D60, owner decision 2026-12-02): **refused** with ``409 INVALID_STATE`` while the community has unresolved
markets, challenges, held submissions, disputes or escrowed YAP; no void cascade before M1.8. The check runs under
the ``FOR UPDATE`` lock and every creation path takes the same row (``FOR SHARE`` for markets and challenges,
``FOR UPDATE`` for invitations and joins) and refuses once ``closed_at`` is set, so a creation and a closure can
never both succeed: whichever commits first wins and the other sees its effect.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_payload

from yapbet.audit import events as audit
from yapbet.communities.service import (
    CommunityClosed,
    LogContext,
    active_role,
    check_version,
    cmid_of,
    insert_policy,
    lock_community,
    policy_record,
    policy_values,
    require_not_closing,
    view,
)
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState
from yapbet.evidence import log
from yapbet.platform.errors import validation_failed


def update(tx: Tx, ctx: LogContext, *, community_id: UUID, user_id: UUID, expected_version: int,
           changes: dict[str, Any]) -> dict[str, Any]:  # fmt: skip
    """``updateCommunity``: owners and admins (rows 3–4). ``changes`` may hold ``name``, ``description``,
    ``house_rules`` (list), ``locale`` and ``policy`` (columns of :data:`~yapbet.communities.service.DEFAULT_POLICY`;
    omitted fields keep their current value). Only real differences count: a different policy appends version
    ``n + 1`` (``POLICY_CHANGED`` in the log), different house rules increment ``house_rules_version`` (the next
    ``acceptInvitation`` echo of the old one gets ``TERMS_CHANGED``), and ``community.version`` increases once per
    changing request (OC-1). A request without a difference changes nothing."""
    require_not_closing(tx, user_id)
    community = lock_community(tx, community_id)
    role = active_role(tx, community_id, user_id)
    if role not in ("OWNER", "ADMIN"):
        raise Forbidden("only owners and admins change the community")
    check_version(community, expected_version)
    if community.closed:
        raise CommunityClosed("the community is closed")
    row = tx.execute(
        "SELECT name, description, house_rules, language FROM community WHERE id = %s", (community_id,)
    ).fetchone()
    assert row is not None
    name, description, rules_text, locale = str(row[0]), str(row[1]), str(row[2]), str(row[3])
    changed: list[str] = []
    if "name" in changes and changes["name"] != name:
        name = changes["name"]
        changed.append("name")
    if "description" in changes and changes["description"] != description:
        description = changes["description"]
        changed.append("description")
    rules_bump = 0
    if "house_rules" in changes:
        new_rules = json.dumps(changes["house_rules"], ensure_ascii=False)
        if new_rules != rules_text:
            rules_text, rules_bump = new_rules, 1
            changed.append("house_rules")
    if "locale" in changes and changes["locale"] != locale:
        locale = changes["locale"]
        changed.append("locale")
    policy_version = community.policy_version
    current = policy_values(tx, community_id, community.policy_version)
    merged = {**current, **changes.get("policy", {})}
    if merged["min_stake"] > merged["stake_cap"]:
        raise validation_failed([{"pointer": "/policy/min_stake", "code": "OUT_OF_RANGE",
                                  "message": "min_stake ≤ stake_cap"}])  # fmt: skip
    if merged != current:
        policy_version += 1
        changed.append("policy")
    if not changed:
        return view(tx, ctx.k_member, community_id, user_id)
    now: datetime = tx.now()
    if policy_version != community.policy_version:
        insert_policy(tx, community_id, policy_version, merged, user_id=user_id, now=now)
    tx.execute(
        """UPDATE community SET name = %s, description = %s, house_rules = %s, language = %s,
                  house_rules_version = house_rules_version + %s, current_policy_version = %s, version = version + 1
            WHERE id = %s""",
        (name, description, rules_text, locale, rules_bump, policy_version, community_id),
    )
    if "policy" in changed:
        cmid = cmid_of(tx, ctx.k_member, community_id, user_id)
        log.append(tx, ctx.signer, community_id=community_id, entry_type="POLICY_CHANGED", source_id=uuid7(),
                   payload=build_payload("POLICY_CHANGED", changed_by=cmid,
                                         policy=policy_record(community_id, merged, now, policy_version)))  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=user_id, action="COMMUNITY_UPDATED", target_type="community",
                 target_id=community_id, community_id=community_id,
                 details={"fields": changed, "policy_version": str(policy_version)})  # fmt: skip
    return view(tx, ctx.k_member, community_id, user_id)


def outstanding(tx: Tx, community_id: UUID) -> dict[str, int]:
    """D60: what keeps a community from closing — unresolved markets and challenges (every non-terminal state,
    including held disputes), held submissions awaiting review, undecided disputes and escrowed YAP of the
    community. Read under the community ``FOR UPDATE`` lock (after waiting for every creation holding it)."""
    row = tx.execute(
        """SELECT (SELECT count(*) FROM market WHERE community_id = %(c)s
                    AND status NOT IN ('SETTLED', 'REJECTED')),
                  (SELECT count(*) FROM challenge WHERE community_id = %(c)s
                    AND status NOT IN ('SETTLED', 'DECLINED', 'WITHDRAWN', 'EXPIRED', 'CANCELLED_MUTUAL')),
                  (SELECT count(*) FROM review_request WHERE community_id = %(c)s AND status = 'PENDING'),
                  (SELECT count(*) FROM dispute WHERE community_id = %(c)s AND status <> 'DECIDED'),
                  (SELECT count(*) FROM ledger_account WHERE community_id = %(c)s AND balance <> 0)""",
        {"c": community_id},
    ).fetchone()
    assert row is not None
    names = ("open_markets", "open_challenges", "pending_reviews", "open_disputes", "funded_escrows")
    return {name: int(value) for name, value in zip(names, row, strict=True) if int(value) > 0}


def close(tx: Tx, ctx: LogContext, *, community_id: UUID, user_id: UUID, expected_version: int,
          confirm_name: str) -> dict[str, Any]:  # fmt: skip
    """``closeCommunity`` (owner only, step-up checked by the router; row 12). Refused while anything of
    :func:`outstanding` exists (D60, ``409 INVALID_STATE``; the counts are named in ``detail``, ``ProblemParams`` has
    no member for them); otherwise sets ``closed_at``, revokes the live invitations (PRV-CC1), increments the version
    and logs ``COMMUNITY_CLOSED``. Nothing is voided in M1.5."""
    require_not_closing(tx, user_id)
    community = lock_community(tx, community_id)
    role = active_role(tx, community_id, user_id)
    if role != "OWNER":
        raise Forbidden("only the owner closes the community")
    check_version(community, expected_version)
    if community.closed:
        raise CommunityClosed("the community is closed")
    if confirm_name != community.name:
        raise validation_failed([{"pointer": "/confirm_name", "code": "NOT_ALLOWED",
                                  "message": "must equal the community name"}])  # fmt: skip
    blocking = outstanding(tx, community_id)
    if blocking:  # ProblemParams has no member for the counts: they are named in the detail
        raise InvalidState("the community has unresolved markets, challenges or other obligations: "
                           + ", ".join(f"{k} {v}" for k, v in sorted(blocking.items())))  # fmt: skip
    now: datetime = tx.now()
    tx.execute("UPDATE community SET closed_at = %s, version = version + 1 WHERE id = %s", (now, community_id))
    revoked = tx.execute(
        """UPDATE invitation SET revoked_at = %s
            WHERE community_id = %s AND revoked_at IS NULL AND uses < max_uses AND expires_at > %s""",
        (now, community_id, now),
    ).rowcount
    cmid = cmid_of(tx, ctx.k_member, community_id, user_id)
    log.append(tx, ctx.signer, community_id=community_id, entry_type="COMMUNITY_CLOSED", source_id=community_id,
               payload=build_payload("COMMUNITY_CLOSED", closed_by=cmid))  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=user_id, action="COMMUNITY_CLOSED", target_type="community",
                 target_id=community_id, community_id=community_id,
                 details={"revoked_invitations": str(revoked)})  # fmt: skip
    return {"community": view(tx, ctx.k_member, community_id, user_id), "voided_markets": 0, "voided_challenges": 0}
