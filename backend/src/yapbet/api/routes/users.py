"""Router: users — getMe, updateMe, requestEmailChange, confirmEmailChange, cancelEmailChange. Owner: stream A (M1.5
integration contracts §2, §3; ``getMe`` re-owned from stream E, now with ``pending_email_change``; ``cancelEmailChange``
added at integration, CR-A3).

The email change follows SEC-E1–E5: step-up, a code to the new address (and to the old one after a passkey
step-up), the identical response for a taken address, other sessions revoked and this one rotated, the SEC-W8
24-hour security hold. ``confirmEmailChange`` first counts wrong codes in a committed transaction, then applies the
change in the keyed transaction (a rolled-back keyed transaction would lose the count).
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, read, read_json, reject_unknown_query, validate, write
from yapbet.api.routes.auth import clean_text, context, k_session, no_content, rate_limits
from yapbet.db.tx import Tx
from yapbet.identity import email_change, emails, users
from yapbet.identity.refusals import TokenInvalid
from yapbet.identity.sessions import NewSession, Principal
from yapbet.platform.errors import validation_failed

router = APIRouter(prefix="/api/v1")


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class UpdateMeRequest(Body):
    display_name: str | None = Field(default=None, min_length=1, max_length=40)
    locale: Literal["en", "ru"] | None = None

    @field_validator("display_name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = clean_text(value)
        if not 1 <= len(text) <= 40:
            raise ValueError("1–40 characters")
        return text


class EmailChangeRequest(Body):
    new_email: str = Field(max_length=254)

    @field_validator("new_email")
    @classmethod
    def _email(cls, value: str) -> str:
        try:
            return emails.normalize(value)
        except emails.InvalidEmail as exc:
            raise ValueError(str(exc)) from None


class EmailChangeConfirmRequest(Body):
    new_address_code: str = Field(pattern=r"^[0-9]{8}$")
    old_address_code: str | None = Field(default=None, pattern=r"^[0-9]{8}$")


@router.get("/users/me")
async def get_me(request: Request, principal: Principal = Depends(auth.any_reader)) -> Response:  # noqa: B008
    """getMe: the caller's own account (members and staff; a ``DELETION_PENDING`` login may read it, api.md §2)."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> dict[str, Any]:
        return users.me(tx, principal.user_id)

    return await read(request, handler)


@router.patch("/users/me")
async def update_me(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """updateMe: display name and/or language (SEC-X4 text rules; at least one field)."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(UpdateMeRequest, raw)
    if body.display_name is None and body.locale is None:
        raise validation_failed([{"pointer": "", "code": "REQUIRED", "message": "display_name or locale"}])

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 200, users.update_me(tx, principal.user_id, display_name=body.display_name, locale=body.locale)

    return await idempotent(request, principal, handler, body=raw)


@router.post("/users/me/email-change")
async def request_email_change(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """requestEmailChange (SEC-E1–E3, E5): step-up; ``202`` with the same body whether or not the address is taken."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(EmailChangeRequest, raw)
    key, ctx, rl = k_session(request), context(request), rate_limits(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        auth.require_step_up(principal, tx.now())
        status = email_change.request_change(tx, key, principal, new_email=body.new_email, ctx=ctx, rate_limits=rl)
        return 202, status.json()

    return await idempotent(request, principal, handler, body=raw)


@router.delete("/users/me/email-change")
async def cancel_email_change(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """cancelEmailChange (M1.5 integration, SEC-R3): any session cancels every pending change, including an operator
    reassignment during its 72-hour delay (CSRF, no step-up: protective); ``404`` when nothing is pending."""
    reject_unknown_query(request)
    ctx = context(request)

    def run(tx: Tx) -> None:
        if not email_change.cancel(tx, principal, ctx=ctx):
            raise auth.not_found()

    return await no_content(request, principal, run)


@router.post("/users/me/email-change/confirm")
async def confirm_email_change(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """confirmEmailChange (SEC-E3/E4, SEC-R3 step 2): both codes when required; on success other sessions are revoked
    and this one rotated (``Set-Cookie``)."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(EmailChangeConfirmRequest, raw)
    auth.require_active_account(principal)
    key, ctx, rl = k_session(request), context(request), rate_limits(request)
    k_member = request.app.state.settings.member_id_key

    def precheck(tx: Tx) -> bool:
        return email_change.check_codes(tx, key, principal, new_code_=body.new_address_code,
                                        old_code=body.old_address_code, rate_limits=rl)  # fmt: skip

    if request.headers.get("idempotency-key") is not None and not await write(request, precheck):
        raise TokenInvalid("the code is not valid")
    rotated: list[NewSession] = []

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        done = email_change.confirm(tx, key, k_member, principal, new_code_=body.new_address_code,
                                    old_code=body.old_address_code, ctx=ctx)  # fmt: skip
        if done.session is not None:
            rotated.append(done.session)
        return 200, done.status.json()

    response = await idempotent(request, principal, handler, body=raw)
    if rotated:
        auth.set_session_cookie(response, rotated[0].token, rotated[0].max_age_seconds)
    return response
