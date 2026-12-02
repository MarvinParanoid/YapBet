"""Router: community log entries, signed heads, verification keys, receipts. Owner: stream F (M1.3 integration contracts
§2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream F edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

* ``listLogEntries`` — log items ``{entry, payload}`` of ``evidence.log.items`` in index order from ``from_index``
  (first page; ``cursor`` and the ``item_id`` filter are not available in the slice);
* ``getLatestSignedHead`` — ``evidence.log.latest_head`` as a ``SignedHead``;
* ``getVerificationKeys`` — public: the signed ``yapbet.key-set/1`` (``Cache-Control: public, max-age=3600``);
* ``getReceipt`` — the caller's own receipt with the signed head it references (others: ``404``).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
from yapbet_canonical import record_hash

from yapbet.api.auth import member_reader, not_found
from yapbet.api.common import log_signer, read, reject_unknown_query
from yapbet.api.responses import envelope, json_response
from yapbet.api.routes.markets import list_limit, path_id
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.evidence import log, receipts
from yapbet.identity.sessions import Principal
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import visible_community

router = APIRouter(prefix="/api/v1")


@router.get("/communities/{community_id}/log/entries")
async def list_log_entries(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    cid = path_id(community_id)

    def handler(tx: Tx) -> Any:
        visible_community(tx, cid, principal.user_id)
        reject_unknown_query(request, frozenset({"cursor", "limit", "from_index", "item_id"}))
        if "item_id" in request.query_params:
            raise validation_failed(
                [{"pointer": "#query/item_id", "code": "NOT_ALLOWED", "message": "not available in this version"}]
            )
        limit = list_limit(request)
        raw = request.query_params.get("from_index", "0")
        if not raw.isdigit() or int(raw) > 2**62:
            raise validation_failed([{"pointer": "#query/from_index", "code": "OUT_OF_RANGE", "message": "≥ 0"}])
        items = log.items(tx, cid, from_index=int(raw), limit=limit)
        data = [
            {
                "community_id": str(cid),
                "index": int(it["entry"]["index"]),
                "entry_type": it["entry"]["type"],
                "entry_hash": record_hash(it["entry"]).hex(),
                "record": it,
            }
            for it in items
        ]
        return data, None

    return await read(request, handler)


@router.get("/communities/{community_id}/log/heads/latest")
async def get_latest_signed_head(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    cid = path_id(community_id)

    def handler(tx: Tx) -> Any:
        visible_community(tx, cid, principal.user_id)
        reject_unknown_query(request)
        head = log.latest_head(tx, cid)
        if head is None:
            raise not_found()
        return receipts.signed_head(tx, cid, int(head["record"]["index"]))

    return await read(request, handler)


@router.get("/verification/keys")
async def get_verification_keys(request: Request) -> Response:
    """Public (no session, canonical formats §3.7): the signed key set of the registered log-signing keys."""
    reject_unknown_query(request)
    signer = log_signer(request)
    settings = request.app.state.settings

    def run() -> dict[str, Any]:
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=True) as tx:
            now = tx.now()
            return envelope(receipts.key_set(tx, signer, operator_id=settings.operator_id, issued_at=now), now)

    body = await run_in_threadpool(run)
    return json_response(200, body, headers={"Cache-Control": "public, max-age=3600"})


@router.get("/receipts/{receipt_id}")
async def get_receipt(request: Request, receipt_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    rid = path_id(receipt_id)

    def handler(tx: Tx) -> Any:
        found = receipts.fetch(tx, rid, principal.user_id)
        if found is None:
            raise not_found()
        reject_unknown_query(request)
        return found

    return await read(request, handler)
