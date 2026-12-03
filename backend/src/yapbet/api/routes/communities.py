"""Router: communities, invitations, members. Owner: stream B (M1.5 integration contracts §2, §3; M1.3: stream E).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream B edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

Existence and membership are decided before the body is read (api.md §3.2, M1.3 contracts §9.1): a non-member gets
the same ``404`` as for an unknown id (SEC-P3), and an id of another community (an invitation, a member) names nothing
here (T-SEC-21). Every policy field of ``CommunityPolicyInput`` may be set (M1.5 lifts the M1.3 restriction). The
version-guarded operations (api.md OC-2: ``updateCommunity``, ``closeCommunity``, ``changeMemberRole``,
``removeMember``, ``transferOwnership``) require ``If-Match: "v<version>"`` — missing → ``428
PRECONDITION_REQUIRED`` (after the body validation), stale → ``412 VERSION_CONFLICT`` under the community lock — and
operations returning the community send its ``ETag``. Rate limits of auth §6.2 (communities, invitations, joins,
preview lookups per client IP behind the trusted proxy only) are consumed in the action's transaction.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BeforeValidator, Field, field_validator
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.client_ip import client_ip
from yapbet.api.common import idempotent, log_signer, paged, read, read_json, reject_unknown_query, validate, write
from yapbet.api.responses import envelope, json_response
from yapbet.api.routes.auth import Body, clean_text
from yapbet.communities import governance, invitations, members, service
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.platform import limits
from yapbet.platform.errors import ProblemError, validation_failed

router = APIRouter(prefix="/api/v1")

YIP_RE = r"^[1-9][0-9]{0,18}$"
DURATION_RE = re.compile(r"^P(?:([0-9]{1,3})D)?(?:T([0-9]{1,4})H)?$")
IF_MATCH_RE = re.compile(r'^"v([0-9]{1,18})"$')


def duration_seconds(value: str) -> int | None:
    m = DURATION_RE.fullmatch(value)
    if m is None or (m[1] is None and m[2] is None):
        return None
    return int(m[1] or 0) * 86400 + int(m[2] or 0) * 3600


class PolicyInput(Body):
    min_stake: str | None = Field(default=None, pattern=YIP_RE)
    stake_cap: str | None = Field(default=None, pattern=YIP_RE)
    dispute_window: str | None = None
    resolver_may_predict: bool | None = None
    subject_may_predict: bool | None = None
    default_visibility: Literal["OPEN", "NAMES_HIDDEN"] | None = None
    members_may_invite: bool | None = None
    challenges_enabled: bool | None = None
    member_markets_allowed: bool | None = None


def _rules(value: list[str]) -> list[str]:
    out = [clean_text(v) for v in value]
    if any(not 1 <= len(v) <= 300 for v in out):
        raise ValueError("each rule is 1–300 characters")
    return out


def _name(value: str) -> str:
    text = clean_text(value)
    if not 3 <= len(text) <= 60:
        raise ValueError("3–60 characters")
    return text


def _description(value: str) -> str:
    return clean_text(value.replace("\r\n", "\n").replace("\n", " ")) if value else value


class CreateCommunityRequest(Body):
    name: str = Field(min_length=3, max_length=60)
    description: str = Field(default="", max_length=500)
    house_rules: list[str] = Field(default_factory=list, max_length=20)
    locale: Literal["en", "ru"]
    policy: PolicyInput | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _name(value)

    @field_validator("description")
    @classmethod
    def _check_description(cls, value: str) -> str:
        return _description(value)

    @field_validator("house_rules")
    @classmethod
    def _check_rules(cls, value: list[str]) -> list[str]:
        return _rules(value)


class UpdateCommunityRequest(Body):
    name: str | None = Field(default=None, min_length=3, max_length=60)
    description: str | None = Field(default=None, max_length=500)
    house_rules: list[str] | None = Field(default=None, max_length=20)
    locale: Literal["en", "ru"] | None = None
    policy: PolicyInput | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str | None) -> str | None:
        return None if value is None else _name(value)

    @field_validator("description")
    @classmethod
    def _check_description(cls, value: str | None) -> str | None:
        return None if value is None else _description(value)

    @field_validator("house_rules")
    @classmethod
    def _check_rules(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _rules(value)


class CloseCommunityRequest(Body):
    confirm_name: str = Field(max_length=60)
    reason: str | None = Field(default=None, max_length=500)


class ChangeRoleRequest(Body):
    role: Literal["ADMIN", "MEMBER"]


class RemoveMemberRequest(Body):
    reason: str = Field(min_length=1, max_length=500)


def _uuid(value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("a UUID")  # noqa: TRY004 - pydantic reports only ValueError as a field error
    return UUID(value)


def _optional_uuid(value: Any) -> Any:
    return None if value is None else _uuid(value)


Uuid = Annotated[UUID, BeforeValidator(_uuid)]
OptionalUuid = Annotated[UUID | None, BeforeValidator(_optional_uuid)]


class TransferOwnershipRequest(Body):
    new_owner_member_id: Uuid


class CreateInvitationRequest(Body):
    expires_in: str = "P7D"
    max_uses: int = Field(default=1, ge=1, le=50)


class AcceptInvitationRequest(Body):
    house_rules_version: int = Field(ge=1)


def _err(pointer: str, code: str, message: str) -> dict[str, str]:
    return {"pointer": pointer, "code": code, "message": message}


def policy_values(policy: PolicyInput | None, *, defaults: bool = True) -> dict[str, Any]:
    """The policy columns of the request; the schema's range rules (CommunityPolicy) → ``OUT_OF_RANGE``. With
    ``defaults`` (creation) ``min_stake ≤ stake_cap`` is checked against the defaults of omitted fields; an update
    checks it against the current version under the lock (``communities.governance``)."""
    if policy is None:
        return {}
    errors: list[dict[str, str]] = []
    out: dict[str, Any] = {}
    if policy.min_stake is not None:
        out["min_stake"] = int(policy.min_stake)
        if not 10_000 <= out["min_stake"] <= 10_000_000:
            errors.append(_err("/policy/min_stake", "OUT_OF_RANGE", "10 000 … 10 000 000 yip"))
    if policy.stake_cap is not None:
        out["stake_cap"] = int(policy.stake_cap)
        if not 10_000 <= out["stake_cap"] <= 10_000_000_000:
            errors.append(_err("/policy/stake_cap", "OUT_OF_RANGE", "10 000 … 10 000 000 000 yip"))
    if policy.dispute_window is not None:
        seconds = duration_seconds(policy.dispute_window)
        if seconds is None:
            errors.append(_err("/policy/dispute_window", "INVALID_FORMAT", "an ISO 8601 duration in days and hours"))
        elif not 86_400 <= seconds <= 259_200:
            errors.append(_err("/policy/dispute_window", "OUT_OF_RANGE", "PT24H … PT72H"))
        else:
            out["dispute_window_s"] = seconds
    for flag in ("resolver_may_predict", "subject_may_predict", "default_visibility", "members_may_invite",
                 "challenges_enabled", "member_markets_allowed"):  # fmt: skip
        if getattr(policy, flag) is not None:
            out[flag] = getattr(policy, flag)
    min_stake = out.get("min_stake", service.DEFAULT_POLICY["min_stake"])
    stake_cap = out.get("stake_cap", service.DEFAULT_POLICY["stake_cap"])
    if defaults and not errors and min_stake > stake_cap:
        errors.append(_err("/policy/min_stake", "OUT_OF_RANGE", "min_stake ≤ stake_cap"))
    if errors:
        raise validation_failed(errors)
    return out


def log_context(request: Request) -> service.LogContext:
    settings = request.app.state.settings
    return service.LogContext(log_signer(request), settings.member_id_key, settings.operator_id,
                              request.app.state.rate_limits)  # fmt: skip


def if_match(request: Request) -> int:
    """api.md OC-2: the version of a strong ``If-Match: "v<version>"``; missing → ``428``, malformed → ``400``."""
    raw = request.headers.get("if-match")
    if raw is None:
        raise ProblemError(428, "PRECONDITION_REQUIRED", "If-Match is required.")
    m = IF_MATCH_RE.fullmatch(raw.strip())
    if m is None:
        raise validation_failed([_err("#header/If-Match", "INVALID_FORMAT", 'the ETag "v<version>"')])
    return int(m[1])


def with_etag(response: Response) -> Response:
    """``ETag: "v<version>"`` of the community a response carries (``Community`` or ``CommunityClosed``)."""
    if response.status_code < 300:
        data = json.loads(bytes(response.body)).get("data") or {}
        community = data.get("community", data) if isinstance(data, dict) else {}
        if isinstance(community, dict) and isinstance(community.get("version"), int):
            response.headers["ETag"] = f'"v{community["version"]}"'
    return response


async def _check(request: Request, fn: Callable[[Tx], Any]) -> None:
    """A read-only existence/membership check before the body is read (``404`` precedes ``400``)."""

    def handler(tx: Tx) -> dict[str, Any]:
        fn(tx)
        return {}

    await read(request, handler)


def _code(code: str) -> str:
    if not service.valid_code(code):
        raise validation_failed([_err("#path/code", "INVALID_FORMAT", "26 base32 characters")])
    return code.upper()


# --- communities ----------------------------------------------------------------------------------------------------


@router.post("/communities")
async def create_community(request: Request, principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008
    """createCommunity (minimal, contracts §3.1)."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(CreateCommunityRequest, raw)
    policy = policy_values(body.policy)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 201, service.create(tx, ctx, user_id=principal.user_id, name=body.name, description=body.description,
                                   house_rules=body.house_rules, locale=body.locale, policy=policy)  # fmt: skip

    return await idempotent(request, principal, handler, body=raw, headers={"ETag": '"v1"'})


@router.get("/communities")
async def list_my_communities(request: Request, principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008
    """listMyCommunities: the caller's active memberships, oldest join first."""
    auth.require_active_account(principal)
    raw = request.query_params.get("include_closed", "true")
    if raw not in ("true", "false"):
        raise validation_failed([_err("#query/include_closed", "INVALID_TYPE", "true or false")])
    include = raw == "true"
    k_member = request.app.state.settings.member_id_key
    return await paged(
        request, principal, "listMyCommunities", {"include_closed": include},
        lambda tx, limit, after, _now: service.list_mine(tx, k_member, principal.user_id, include_closed=include,
                                                         limit=limit, after=after),
        extra=frozenset({"include_closed"}),
    )  # fmt: skip


@router.get("/communities/{community_id}")
async def get_community(request: Request, community_id: UUID,
                        principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """getCommunity (``ETag: "v<version>"``, api.md OC-1)."""
    k_member = request.app.state.settings.member_id_key
    version: list[int] = []

    def handler(tx: Tx) -> dict[str, Any]:
        data = service.view(tx, k_member, community_id, principal.user_id)
        reject_unknown_query(request)
        auth.require_active_account(principal)
        version.append(int(data["version"]))
        return data

    response = await read(request, handler)
    response.headers["ETag"] = f'"v{version[0]}"'
    return response


@router.get("/communities/{community_id}/members")
async def list_members(request: Request, community_id: UUID,
                       principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """listMembers (by join time); ``status=ALL`` only for owners and admins."""
    k_member = request.app.state.settings.member_id_key
    status = request.query_params.get("status", "ACTIVE")

    def before(tx: Tx) -> None:
        service.active_role(tx, community_id, principal.user_id)
        auth.require_active_account(principal)
        if status not in ("ACTIVE", "ALL"):
            raise validation_failed([_err("#query/status", "NOT_ALLOWED", "ACTIVE or ALL")])

    return await paged(
        request, principal, f"listMembers:{community_id}", {"status": status},
        lambda tx, limit, after, _now: service.members(tx, k_member, community_id, principal.user_id, status=status,
                                                       limit=limit, after=after),
        extra=frozenset({"status"}), before=before,
    )  # fmt: skip


# --- invitations ----------------------------------------------------------------------------------------------------


@router.post("/communities/{community_id}/invitations")
async def create_invitation(request: Request, community_id: UUID,
                            principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """createInvitation: owners and admins; the code is shown once (SEC-I7)."""
    await _check(request, lambda tx: service.active_role(tx, community_id, principal.user_id))
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(CreateInvitationRequest, raw)
    seconds = duration_seconds(body.expires_in)
    if seconds is None:
        raise validation_failed([_err("/expires_in", "INVALID_FORMAT", "an ISO 8601 duration in days and hours")])
    if not 3600 <= seconds <= 30 * 86400:
        raise validation_failed([_err("/expires_in", "OUT_OF_RANGE", "PT1H … P30D")])
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 201, service.create_invitation(tx, ctx, community_id=community_id, user_id=principal.user_id,
                                              expires_in_s=seconds, max_uses=body.max_uses)  # fmt: skip

    return await idempotent(request, principal, handler, body=raw)


@router.get("/invitations/{code}")
async def get_invitation_preview(request: Request, code: str) -> Response:
    """getInvitationPreview: public (SEC-I3); ``already_member`` only with a valid member session. Per client IP
    (trusted proxy hops only, M1.5 contracts §5.2): 10 failed lookups and 60 previews per hour (SEC-I4, auth §6.2); an
    IP over its failed-lookup budget gets ``429`` for every lookup until the window resets."""
    canonical = _code(code)
    reject_unknown_query(request)
    principal = await auth._principal(request)
    viewer = None if principal is None or principal.is_staff else principal.user_id
    rl: limits.RateLimits = request.app.state.rate_limits
    ip = limits.ip_digest(request.app.state.settings.session_key, client_ip(request))
    failed = rl.limit("invitation_preview_failed.ip_hour", f"invitation_preview_failed:ip:{ip}")
    found = rl.limit("invitation_preview_ok.ip_hour", f"invitation_preview_ok:ip:{ip}")

    def handler(tx: Tx) -> tuple[dict[str, Any], Any] | None:
        limits.exceeded(tx, [failed])
        if not service.invitation_exists(tx, canonical):
            return None
        limits.consume(tx, [found])
        return service.preview(tx, canonical, viewer), tx.now()

    result = await write(request, handler)
    if result is None:
        await write(request, lambda tx: limits.add(tx, [failed]))  # counted even though the answer is 404
        raise auth.not_found()
    data, now = result
    return json_response(200, envelope(data, now), headers={"Referrer-Policy": "no-referrer"})


@router.post("/invitations/{code}/join")
async def accept_invitation(request: Request, code: str,
                            principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """acceptInvitation: membership + ``cmid`` + the first join's welcome-grant decision in one transaction."""
    canonical = _code(code)

    def exists(tx: Tx) -> None:
        if not service.invitation_exists(tx, canonical):
            raise auth.not_found()

    await _check(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(AcceptInvitationRequest, raw)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 201, service.accept(tx, ctx, code=canonical, user_id=principal.user_id,
                                   house_rules_version=body.house_rules_version)  # fmt: skip

    return await idempotent(request, principal, handler, body=raw)


# --- M1.5: settings, closure, roles, leaving (stream B) --------------------------------------------------------------


async def _member_exists(request: Request, principal: Principal, community_id: UUID, member_id: UUID) -> None:
    """Membership of the caller, then the path member in **this** community (``404`` for both, T-SEC-21)."""
    k_member = request.app.state.settings.member_id_key

    def check(tx: Tx) -> None:
        service.active_role(tx, community_id, principal.user_id)
        if service.find_member(tx, k_member, community_id, member_id) is None:
            raise auth.not_found()

    await _check(request, check)


@router.patch("/communities/{community_id}")
async def update_community(request: Request, community_id: UUID,
                           principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """updateCommunity (owners and admins; ``If-Match``): name, description, house rules, locale, policy version."""
    await _check(request, lambda tx: service.active_role(tx, community_id, principal.user_id))
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(UpdateCommunityRequest, raw)
    if not body.model_fields_set:
        raise validation_failed([_err("", "REQUIRED", "at least one field")])
    changes: dict[str, Any] = {f: getattr(body, f) for f in ("name", "description", "house_rules", "locale")
                               if f in body.model_fields_set and getattr(body, f) is not None}  # fmt: skip
    if body.policy is not None:
        changes["policy"] = policy_values(body.policy, defaults=False)
    expected = if_match(request)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 200, governance.update(tx, ctx, community_id=community_id, user_id=principal.user_id,
                                      expected_version=expected, changes=changes)  # fmt: skip

    return with_etag(await idempotent(request, principal, handler, body=raw))


@router.post("/communities/{community_id}/closure")
async def close_community(request: Request, community_id: UUID,
                          principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """closeCommunity (owner, step-up, ``If-Match``): refused while anything is unresolved (D60, DEC-2)."""
    await _check(request, lambda tx: service.active_role(tx, community_id, principal.user_id))
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(CloseCommunityRequest, raw)
    expected = if_match(request)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        auth.require_step_up(principal, tx.now())
        return 200, governance.close(tx, ctx, community_id=community_id, user_id=principal.user_id,
                                     expected_version=expected, confirm_name=body.confirm_name)  # fmt: skip

    return with_etag(await idempotent(request, principal, handler, body=raw))


@router.put("/communities/{community_id}/members/{member_id}/role")
async def change_member_role(request: Request, community_id: UUID, member_id: UUID,
                             principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """changeMemberRole (owner only; ``If-Match``)."""
    await _member_exists(request, principal, community_id, member_id)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(ChangeRoleRequest, raw)
    expected = if_match(request)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 200, members.change_role(tx, ctx, community_id=community_id, user_id=principal.user_id,
                                        member_id=member_id, role=body.role, expected_version=expected)  # fmt: skip

    return await idempotent(request, principal, handler, body=raw)


@router.post("/communities/{community_id}/members/{member_id}/removal")
async def remove_member(request: Request, community_id: UUID, member_id: UUID,
                        principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """removeMember (owner; admins remove members only; ``If-Match``)."""
    await _member_exists(request, principal, community_id, member_id)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(RemoveMemberRequest, raw)
    expected = if_match(request)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 200, members.remove_member(tx, ctx, community_id=community_id, user_id=principal.user_id,
                                          member_id=member_id, expected_version=expected,
                                          reason=body.reason)  # fmt: skip

    return await idempotent(request, principal, handler, body=raw)


@router.post("/communities/{community_id}/leave")
async def leave_community(request: Request, community_id: UUID,
                          principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """leaveCommunity (the owner of an open community transfers first: ``OWNER_MUST_TRANSFER``)."""
    await _check(request, lambda tx: service.active_role(tx, community_id, principal.user_id))
    reject_unknown_query(request)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 200, members.leave(tx, ctx, community_id=community_id, user_id=principal.user_id)

    return await idempotent(request, principal, handler)


@router.post("/communities/{community_id}/ownership-transfer")
async def transfer_ownership(request: Request, community_id: UUID,
                             principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """transferOwnership (owner, step-up, ``If-Match``) to an active admin."""
    await _check(request, lambda tx: service.active_role(tx, community_id, principal.user_id))
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(TransferOwnershipRequest, raw)
    expected = if_match(request)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        auth.require_step_up(principal, tx.now())
        return 200, members.transfer_ownership(tx, ctx, community_id=community_id, user_id=principal.user_id,
                                               new_owner_member_id=body.new_owner_member_id,
                                               expected_version=expected)  # fmt: skip

    return with_etag(await idempotent(request, principal, handler, body=raw))


# --- M1.5: invitation administration ---------------------------------------------------------------------------------


@router.get("/communities/{community_id}/invitations")
async def list_invitations(request: Request, community_id: UUID,
                           principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """listInvitations: owners and admins see all, members their own; never a code (SEC-I7)."""
    k_member = request.app.state.settings.member_id_key
    status = request.query_params.get("status", "ACTIVE")

    def before(tx: Tx) -> None:
        service.active_role(tx, community_id, principal.user_id)
        auth.require_active_account(principal)
        if status not in ("ACTIVE", "ALL"):
            raise validation_failed([_err("#query/status", "NOT_ALLOWED", "ACTIVE or ALL")])

    return await paged(
        request, principal, f"listInvitations:{community_id}", {"status": status},
        lambda tx, limit, after, _now: invitations.list_for(tx, k_member, community_id, principal.user_id,
                                                            status=status, limit=limit, after=after),
        extra=frozenset({"status"}), before=before,
    )  # fmt: skip


async def no_content(request: Request, principal: Principal, fn: Callable[[Tx], None]) -> Response:
    """A naturally idempotent ``204`` write: with an ``Idempotency-Key`` it is honoured (api.md §5), without one the
    write simply runs (OpenAPI: the key is optional)."""
    if request.headers.get("idempotency-key") is None:
        await write(request, fn)
        return Response(status_code=204)

    def handler(tx: Tx) -> tuple[int, None]:
        fn(tx)
        return 204, None

    replayed = (await idempotent(request, principal, handler)).headers.get("Idempotent-Replayed")
    return Response(status_code=204, headers={"Idempotent-Replayed": replayed} if replayed else None)


@router.delete("/communities/{community_id}/invitations/{invitation_id}")
async def revoke_invitation(request: Request, community_id: UUID, invitation_id: UUID,
                            principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """revokeInvitation (owners and admins; members their own, c3): immediate, joined members unaffected."""

    def exists(tx: Tx) -> None:
        service.active_role(tx, community_id, principal.user_id)
        if not invitations.belongs(tx, community_id, invitation_id):
            raise auth.not_found()

    await _check(request, exists)
    reject_unknown_query(request)
    ctx = log_context(request)

    def run(tx: Tx) -> None:
        auth.require_active_account(principal)
        invitations.revoke(tx, ctx, community_id=community_id, user_id=principal.user_id, invitation_id=invitation_id)

    return await no_content(request, principal, run)
