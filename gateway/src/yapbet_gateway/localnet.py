"""C2: :class:`ChainAdapter` over the CometBFT RPC of the gateway's OWN YapChain node.

Reads use ABCI ``abci_query`` paths that exist at the pin (``/chain``, ``/params``, ``/account/<addr>``,
``/tx/<yap_tx_id>``, ``/executed/<addr>/<nonce>``; the last three are YapChain's internal interface until M2.8.5)
and CometBFT ``/block``, ``/block_results``, ``/tx?hash=``. Submission is ``broadcast_tx_sync`` and is classified
honestly: a failed connection is "definitely not sent"; anything that fails after the request may have arrived is
"unknown".
"""

from __future__ import annotations

import base64
import datetime as dt
import http.client
import json
import urllib.parse
from typing import Any

from .errors import ChainUnavailable
from .hashing import TxIdentifiers
from .model import (
    CODE_BY_NAME,
    AccountState,
    Block,
    BlockTx,
    ChainParams,
    CometTxResult,
    Execution,
    Inclusion,
    NetworkIdentity,
    SubmitKind,
    SubmitOutcome,
    TxInclusions,
    code_name,
)


class _NotSentError(Exception):
    pass


class _AfterSendError(Exception):
    pass


def rfc3339_to_ms(text: str) -> int:
    """CometBFT header time (nanosecond RFC 3339, UTC) -> Unix ms, floored like yapd's block time."""
    if not text.endswith("Z"):
        raise ValueError(f"expected UTC time, got {text!r}")
    base, _, frac = text[:-1].partition(".")
    secs = int(dt.datetime.fromisoformat(base).replace(tzinfo=dt.UTC).timestamp())
    ms = int((frac + "000")[:3]) if frac else 0
    return secs * 1000 + ms


class LocalnetAdapter:
    def __init__(self, rpc_url: str, *, timeout_s: float = 5.0, name: str = "localnet") -> None:
        u = urllib.parse.urlsplit(rpc_url)
        if u.scheme != "http" or not u.hostname:
            raise ValueError("localnet RPC must be http://host:port (the own node on a private interface)")
        self.rpc_url = rpc_url
        self._host = u.hostname
        self._port = u.port or 26657
        self.timeout_s = timeout_s
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_real(self) -> bool:
        return True

    # ------------------------------------------------------------------ transport

    def _get(self, path: str) -> dict[str, Any]:
        conn = http.client.HTTPConnection(self._host, self._port, timeout=self.timeout_s)
        try:
            try:
                conn.connect()
            except OSError as e:
                raise _NotSentError(str(e)) from e
            try:
                conn.request("GET", path)
                resp = conn.getresponse()
                body = resp.read()
            except (OSError, http.client.HTTPException) as e:
                raise _AfterSendError(f"{type(e).__name__}: {e}") from e
        finally:
            conn.close()
        try:
            out = json.loads(body)
        except ValueError as e:
            raise _AfterSendError(f"unparseable RPC answer (HTTP {resp.status})") from e
        if not isinstance(out, dict):
            raise _AfterSendError("RPC answer is not an object")
        return out

    def _read(self, path: str) -> dict[str, Any]:
        try:
            return self._get(path)
        except (_NotSentError, _AfterSendError) as e:
            raise ChainUnavailable(f"{self._name} {path.split('?', maxsplit=1)[0]}: {e}") from e

    def rpc(self, method: str, **params: str) -> dict[str, Any]:
        q = urllib.parse.urlencode(params)
        out = self._read(f"/{method}" + (f"?{q}" if q else ""))
        if "error" in out:
            raise ChainUnavailable(f"{method}: {out['error']}")
        result = out.get("result")
        if not isinstance(result, dict):
            raise ChainUnavailable(f"{method}: no result")
        return result

    def abci(self, path: str) -> tuple[int, dict[str, Any]]:
        """``abci_query`` -> (answering height, decoded JSON value). A non-zero code is an error."""
        r = self.rpc("abci_query", path=json.dumps(path))
        resp = r["response"]
        code = int(resp.get("code", 0))
        if code != 0:
            raise ChainUnavailable(f"abci {path}: code {code} {resp.get('log')}")
        value = json.loads(base64.b64decode(resp.get("value") or b""))
        if not isinstance(value, dict):
            raise ChainUnavailable(f"abci {path}: value is not an object")
        return int(resp["height"]), value

    # ------------------------------------------------------------------ ChainAdapter

    def node_network(self) -> str:
        """``status.node_info.network`` (CometBFT's view of the chain id)."""
        return str(self.rpc("status")["node_info"]["network"])

    def node_status(self) -> dict[str, Any]:
        return self.rpc("status")

    def network_identity(self) -> NetworkIdentity:
        _, j = self.abci("/chain")
        return NetworkIdentity(
            chain_id=str(j["chain_id"]),
            genesis_hash=str(j["genesis_hash"]),
            height=int(j["height"]),
            last_block_time_ms=int(j["last_block_time_ms"]),
        )

    def params(self) -> ChainParams:
        _, j = self.abci("/params")
        return ChainParams(
            min_fee=int(j["min_fee"]),
            account_creation_fee=int(j["account_creation_fee"]),
            max_memo_bytes=int(j["max_memo_bytes"]),
            max_tx_ttl_ms=int(j["max_tx_ttl_ms"]),
            max_tx_bytes=int(j["max_tx_bytes"]),
        )

    def account(self, address: str) -> AccountState:
        h, j = self.abci(f"/account/{address}")
        return AccountState(
            address=str(j["address"]),
            exists=bool(j["exists"]),
            balance=int(j["balance"]),
            nonce=int(j["nonce"]),
            height=h,
        )

    def block(self, height: int) -> Block | None:
        out = self._read(f"/block?height={int(height)}")
        if "error" in out:
            return None  # above the current height (or pruned)
        b = out["result"]["block"]
        raw = [base64.b64decode(t) for t in (b["data"].get("txs") or [])]
        res = self.rpc("block_results", height=str(height))
        codes = [int(r.get("code", 0)) for r in (res.get("txs_results") or [])]
        if len(codes) != len(raw):
            raise ChainUnavailable(f"block {height}: {len(raw)} txs but {len(codes)} results")
        txs = tuple(
            BlockTx(tx_bytes=t, ids=TxIdentifiers.of(t), index=i, code=c)
            for i, (t, c) in enumerate(zip(raw, codes, strict=True))
        )
        block_hash = str(out["result"]["block_id"]["hash"]).lower()
        return Block(
            height=int(b["header"]["height"]), time_ms=rfc3339_to_ms(b["header"]["time"]), txs=txs, hash=block_hash
        )

    def executed(self, sender: str, nonce: int) -> Execution:
        h, j = self.abci(f"/executed/{sender}/{int(nonce)}")
        exists = bool(j["exists"])
        return Execution(
            sender=str(j["sender"]),
            nonce=int(j["nonce"]),
            exists=exists,
            yap_tx_id=str(j["tx_id"]) if exists else None,
            height=int(j["height"]) if exists else None,
            index=int(j["index"]) if exists else None,
            answered_height=h,
        )

    def tx_inclusions(self, yap_tx_id: str) -> TxInclusions:
        h, j = self.abci(f"/tx/{yap_tx_id}")
        inc = tuple(
            Inclusion(
                height=int(i["height"]), index=int(i["index"]), code=int(i["code"]), code_name=str(i["code_name"])
            )
            for i in j["inclusions"]
        )
        return TxInclusions(yap_tx_id=str(j["tx_id"]), inclusions=inc, executed=bool(j["executed"]), answered_height=h)

    def tx_by_cometbft_hash(self, cometbft_tx_hash: str) -> CometTxResult | None:
        out = self._read(f"/tx?hash=0x{cometbft_tx_hash.upper()}")
        if "error" in out:
            data = str(out["error"].get("data", ""))
            if "not found" in data:
                return None  # not in this node's index: NOT a proof of anything
            raise ChainUnavailable(f"tx: {out['error']}")
        r = out["result"]
        return CometTxResult(
            cometbft_tx_hash=str(r["hash"]).lower(),
            height=int(r["height"]),
            index=int(r["index"]),
            code=int(r["tx_result"].get("code", 0)),
        )

    def submit(self, tx_bytes: bytes) -> SubmitOutcome:
        try:
            out = self._get(f"/broadcast_tx_sync?tx=0x{tx_bytes.hex()}")
        except _NotSentError as e:
            return SubmitOutcome(SubmitKind.DEFINITELY_NOT_SENT, detail=f"connection failed: {e}")
        except _AfterSendError as e:
            return SubmitOutcome(SubmitKind.UNKNOWN, detail=f"answer lost after sending: {e}")
        if "error" in out:
            data = str(out["error"].get("data", "")) + " " + str(out["error"].get("message", ""))
            if "already exists in cache" in data:
                return SubmitOutcome(SubmitKind.ALREADY_KNOWN, detail=data.strip(), raw=out)
            if "mempool is full" in data:
                return SubmitOutcome(SubmitKind.REJECTED, detail=data.strip(), raw=out)
            return SubmitOutcome(SubmitKind.UNKNOWN, detail=f"RPC error: {data.strip()}", raw=out)
        r = out.get("result") or {}
        code = int(r.get("code", 0))
        if code == 0:
            return SubmitOutcome(SubmitKind.ACCEPTED, code=0, code_name="OK", raw=out)
        name = str(r.get("log") or code_name(code))
        return SubmitOutcome(
            SubmitKind.REJECTED, code=code, code_name=name if name in CODE_BY_NAME else code_name(code), raw=out
        )
