"""Router: community log entries, signed heads, verification keys, receipts. Owner: stream F (M1.3 integration contracts
§2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream F edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

* ``listLogEntries`` — log items ``{entry, payload}`` of ``evidence.log.items`` in index order from ``from_index``
  (first page; ``cursor`` and the ``item_id`` filter are not available in the slice);
* ``getLatestSignedHead`` — ``evidence.log.latest_head`` as a ``SignedHead``;
* ``getVerificationKeys`` — public: the signed ``yapbet.key-set/1`` (``Cache-Control: public, max-age=3600``);
* ``getReceipt`` — the caller's own receipt with the signed head it references (others: ``404``);
* ``listMyReceipts`` (M1.6 stream B, granted edit) — the caller's own receipts, newest first, signed keyset cursor;
* ``listMyInclusionProofs`` (M1.6 stream B, granted edit) — proofs of the caller's own names-hidden leaves against the
  padded C3 root once the market is closed (``409 INVALID_STATE`` before; Open markets: empty).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
from yapbet_canonical import record_hash

from yapbet.api.auth import member_reader, not_found, require_active_account
from yapbet.api.common import log_signer, paged, read, reject_unknown_query
from yapbet.api.responses import envelope, json_response
from yapbet.api.routes.item_common import list_limit, path_id
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.errors import InvalidState
from yapbet.evidence import log, receipts
from yapbet.identity.sessions import Principal
from yapbet.markets import commitments, visibility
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


@router.get("/communities/{community_id}/log/heads")
async def list_signed_heads(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    """listSignedHeads (stream B, M1.5 contracts §2.4 granted edit): every signed head of the community log, newest
    first (index descending, then signing time, then key); members only (SEC-P3); keyset-paged with signed cursors.
    """
    cid = path_id(community_id)

    def before(tx: Tx) -> None:
        visible_community(tx, cid, principal.user_id)
        require_active_account(principal)

    def page(tx: Tx, limit: int, after: list[str] | None, _now: Any) -> tuple[list[dict[str, Any]], list[str] | None]:
        a_idx, a_key = (int(after[0]), after[1]) if after else (None, "")
        rows = tx.execute(
            """SELECT idx, entry_hash, key_id, signature, signed_at FROM signed_head
                WHERE community_id = %s AND (%s::bigint IS NULL OR (idx, key_id) < (%s::bigint, %s))
                ORDER BY idx DESC, key_id DESC LIMIT %s""",
            (cid, a_idx, a_idx, a_key, limit + 1),
        ).fetchall()
        data = []
        for idx, entry_hash, key_id, signature, signed_at in rows[:limit]:
            record = {
                "schema": "yapbet.head/1",
                "community_id": str(cid),
                "index": str(idx),
                "entry_hash": bytes(entry_hash).hex(),
                "signed_at": log.format_timestamp(signed_at),
            }
            data.append({"community_id": str(cid), "index": int(idx), "entry_hash": record["entry_hash"],
                         "signed_at": record["signed_at"], "record": record, "key_id": str(key_id),
                         "signature": bytes(signature).hex()})  # fmt: skip
        nxt = [str(rows[limit - 1][0]), str(rows[limit - 1][2])] if len(rows) > limit else None
        return data, nxt

    return await paged(request, principal, f"listSignedHeads:{cid}", {}, page, before=before)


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


@router.get("/users/me/receipts")
async def list_my_receipts(request: Request, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    """listMyReceipts (stream B, M1.6 contracts §2.4 granted edit): own receipts only (PRV-T3)."""
    parsed: dict[str, UUID | None] = {}
    for name in ("community_id", "market_id", "challenge_id"):
        raw = request.query_params.get(name)
        try:
            parsed[name] = None if raw is None else UUID(raw)
        except ValueError:
            raise validation_failed(
                [{"pointer": f"#query/{name}", "code": "INVALID_FORMAT", "message": "a UUID"}]
            ) from None
    if parsed["market_id"] is not None and parsed["challenge_id"] is not None:
        raise validation_failed(
            [{"pointer": "#query/challenge_id", "code": "NOT_ALLOWED", "message": "market_id or challenge_id"}]
        )
    item_type, item_id = (
        ("MARKET", parsed["market_id"]) if parsed["market_id"] else ("CHALLENGE", parsed["challenge_id"])
    )
    filters = {k: None if v is None else str(v) for k, v in parsed.items()}

    def page(tx: Tx, limit: int, after: list[str] | None, _now: Any) -> tuple[list[dict[str, Any]], list[str] | None]:
        return receipts.list_for_user(tx, principal.user_id, community_id=parsed["community_id"], item_type=item_type,
                                      item_id=item_id, limit=limit, after=after)  # fmt: skip

    return await paged(request, principal, "listMyReceipts", filters, page,
                       extra=frozenset({"community_id", "market_id", "challenge_id"}),
                       before=lambda _tx: require_active_account(principal))  # fmt: skip


@router.get("/markets/{market_id}/inclusion-proofs")
async def list_my_inclusion_proofs(
    request: Request,
    market_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    """listMyInclusionProofs (stream B, M1.6 contracts §2.4 granted edit): own leaves only."""
    mid = path_id(market_id)

    def before(tx: Tx) -> None:
        m = visibility.member_access(tx, mid, principal.user_id)
        require_active_account(principal)
        if m.names_hidden and commitments.checkpoint_entry_index(tx, m) is None:
            raise InvalidState("Proofs are available once the market is closed.")

    def page(tx: Tx, limit: int, after: list[str] | None, _now: Any) -> tuple[list[dict[str, Any]], list[str] | None]:
        m = visibility.member_access(tx, mid, principal.user_id)
        return commitments.leaf_proofs(tx, m, principal.user_id, limit, after)

    return await paged(request, principal, f"listMyInclusionProofs:{mid}", {}, page, before=before)
