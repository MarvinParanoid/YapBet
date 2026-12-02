"""Router: communities, invitations, members. Owner: stream E (M1.3 integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream E edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

Existence and membership are decided before the body is read (api.md §3.2, contracts §9.1): a non-member gets the
same ``404`` as for an unknown id (SEC-P3). Minimal ``createCommunity`` (contracts §3.1): only ``min_stake``,
``stake_cap``, ``dispute_window``, ``resolver_may_predict`` and ``challenges_enabled`` may be set in ``policy``; the
other policy fields are refused with ``NOT_ALLOWED``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, log_signer, paged, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.auth import Body, clean_text
from yapbet.communities import service
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.platform.errors import validation_failed

router = APIRouter(prefix="/api/v1")

YIP_RE = r"^[1-9][0-9]{0,18}$"
DURATION_RE = re.compile(r"^P(?:([0-9]{1,3})D)?(?:T([0-9]{1,4})H)?$")
REFUSED_POLICY_FIELDS = ("subject_may_predict", "default_visibility", "members_may_invite", "member_markets_allowed")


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
    challenges_enabled: bool | None = None
    # the schema allows them; the slice refuses them (NOT_ALLOWED, contracts §3)
    subject_may_predict: Any = None
    default_visibility: Any = None
    members_may_invite: Any = None
    member_markets_allowed: Any = None


class CreateCommunityRequest(Body):
    name: str = Field(min_length=3, max_length=60)
    description: str = Field(default="", max_length=500)
    house_rules: list[str] = Field(default_factory=list, max_length=20)
    locale: Literal["en", "ru"]
    policy: PolicyInput | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        text = clean_text(value)
        if not 3 <= len(text) <= 60:
            raise ValueError("3–60 characters")
        return text

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        return clean_text(value.replace("\r\n", "\n").replace("\n", " ")) if value else value

    @field_validator("house_rules")
    @classmethod
    def _rules(cls, value: list[str]) -> list[str]:
        out = [clean_text(v) for v in value]
        if any(not 1 <= len(v) <= 300 for v in out):
            raise ValueError("each rule is 1–300 characters")
        return out


class CreateInvitationRequest(Body):
    expires_in: str = "P7D"
    max_uses: int = Field(default=1, ge=1, le=50)


class AcceptInvitationRequest(Body):
    house_rules_version: int = Field(ge=1)


def _err(pointer: str, code: str, message: str) -> dict[str, str]:
    return {"pointer": pointer, "code": code, "message": message}


def policy_values(policy: PolicyInput | None) -> dict[str, Any]:
    """The policy columns of the request; the schema's range rules (CommunityPolicy) → ``OUT_OF_RANGE``."""
    if policy is None:
        return {}
    errors = [_err(f"/policy/{f}", "NOT_ALLOWED", "not settable in this version")
              for f in REFUSED_POLICY_FIELDS if f in policy.model_fields_set]  # fmt: skip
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
    for flag in ("resolver_may_predict", "challenges_enabled"):
        if getattr(policy, flag) is not None:
            out[flag] = getattr(policy, flag)
    min_stake = out.get("min_stake", service.DEFAULT_POLICY["min_stake"])
    stake_cap = out.get("stake_cap", service.DEFAULT_POLICY["stake_cap"])
    if not errors and min_stake > stake_cap:
        errors.append(_err("/policy/min_stake", "OUT_OF_RANGE", "min_stake ≤ stake_cap"))
    if errors:
        raise validation_failed(errors)
    return out


def log_context(request: Request) -> service.LogContext:
    settings = request.app.state.settings
    return service.LogContext(log_signer(request), settings.member_id_key, settings.operator_id)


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
    """getInvitationPreview: public (SEC-I3); ``already_member`` only with a valid member session."""
    canonical = _code(code)
    reject_unknown_query(request)
    principal = await auth._principal(request)
    viewer = None if principal is None or principal.is_staff else principal.user_id

    def handler(tx: Tx) -> dict[str, Any]:
        return service.preview(tx, canonical, viewer)

    response = await read(request, handler)
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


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
