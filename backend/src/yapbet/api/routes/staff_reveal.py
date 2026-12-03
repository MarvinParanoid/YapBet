"""Router: ``staffRevealIdentity`` (``POST /staff/identity-reveals``; M1.8 integration contracts §7.7, D116, D42
policy §7;
stream C; coordinator decision Q-C1: an HTTP operation, not a CLI). OPERATOR only — every other principal (a member, a
moderator, no session) gets the route-hiding ``404`` or ``401`` — behind the staff step-up (SEC-ST3, 5 minutes), with an
``Idempotency-Key``. One request reveals one account's display name and e-mail address for one case; see
:mod:`yapbet.moderation.reveal` for the case, ground, justification and audit rules.

Validation order (api.md §3.2): session and CSRF → body (``400``) → the transaction: step-up (``403
STEP_UP_REQUIRED``) →
rate limit (``429``) → case and subject checks (``400``). The revealed values are in the response only: never logged,
never in the community log, never in the audit record.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BeforeValidator, Field
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, read_json, reject_unknown_query, validate
from yapbet.api.routes.item_common import Body, RequiredMemberId, Text
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.moderation import reveal

router = APIRouter(prefix="/api/v1")

operator_writer = auth.staff_writer("OPERATOR")


def _date(value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("a date YYYY-MM-DD")  # noqa: TRY004 - pydantic reports only ValueError as a field error
    return date.fromisoformat(value)


class ExceptionIn(Body):
    """D42 §9.2: a documented, justified exception to the default in-app notification, with its review date."""

    reason: Annotated[Text, Field(min_length=20, max_length=1000)]
    review_on: Annotated[date, BeforeValidator(_date)]


class RevealIn(Body):
    report_id: RequiredMemberId  # the case: an existing moderation case (report)
    ground: Literal["G1", "G2", "G3", "G4"]
    market_id: RequiredMemberId
    pseudonym: Annotated[int, Field(strict=True, ge=100000, le=999999)]
    justification: Annotated[Text, Field(min_length=20, max_length=2000)]
    notification_exception: ExceptionIn | None = None


@router.post("/staff/identity-reveals")
async def staff_reveal_identity(
    request: Request,
    principal: Principal = Depends(operator_writer),  # noqa: B008
) -> Response:
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(RevealIn, raw)
    exc = None
    if body.notification_exception is not None:
        exc = reveal.NotificationException(body.notification_exception.reason, body.notification_exception.review_on)

    def handler(tx: Tx) -> tuple[int, Any]:
        auth.require_staff_step_up(principal, tx.now(), production=request.app.state.settings.is_production)
        out = reveal.reveal(
            tx, staff_user_id=principal.user_id, case_id=body.report_id, ground=body.ground,
            justification=body.justification, market_id=body.market_id, pseudonym=body.pseudonym, exception=exc,
        )  # fmt: skip
        return 201, out

    return await idempotent(request, principal, handler, body=raw, retain=reveal.reference)
