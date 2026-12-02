"""R-2, R-5: identifiers, Bech32m addresses and the verification decoder against YapChain's vectors at the pin.

Every case of tx.json, address.json, tagged_hash.json and bech32m.json is checked.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import VECTORS, load_vectors
from yapbet_gateway.bech32m import AddressError, bech32m_decode, decode_address, encode_address
from yapbet_gateway.decoder import BurnPayload, ClaimPayload, DecodeError, TransferPayload, decode_signed_tx
from yapbet_gateway.errors import SignedTxMismatch
from yapbet_gateway.hashing import TxIdentifiers, account_id_from_pubkey, cometbft_tx_hash, tagged_hash, yap_tx_id
from yapbet_gateway.model import ChainParams
from yapbet_gateway.verifier import IntendedTx, verify_signed_tx

TX = load_vectors("tx.json")
ADDR = load_vectors("address.json")
TAGGED = load_vectors("tagged_hash.json")
BECH = load_vectors("bech32m.json")
PIN_COMMIT = "093927a40d64a2b3f3a22d7591e495cd203cdcec"


def test_vector_copies_are_the_pinned_files() -> None:
    src = json.loads((VECTORS / "SOURCE.json").read_text())
    assert src["commit"] == PIN_COMMIT
    for name, digest in src["sha256"].items():
        assert hashlib.sha256((VECTORS / name).read_bytes()).hexdigest() == digest, name
    for d in (TX, ADDR, TAGGED, BECH):
        assert d["protocol"] == 2


@pytest.mark.skipif(not os.environ.get("YAPCHAIN_SRC"), reason="set YAPCHAIN_SRC to a clone of the pin")
def test_vector_copies_equal_the_pinned_clone() -> None:
    root = Path(os.environ["YAPCHAIN_SRC"])
    for name in ("tx.json", "address.json", "tagged_hash.json", "bech32m.json"):
        assert (root / "test-vectors" / name).read_bytes() == (VECTORS / name).read_bytes(), name


@pytest.mark.parametrize("case", TAGGED["vectors"]["hashes"], ids=lambda c: f"{c['tag']}:{len(c['msg']) // 2}")
def test_tagged_hash(case: dict[str, Any]) -> None:
    assert tagged_hash(case["tag"], bytes.fromhex(case["msg"])).hex() == case["digest"]


ENCODE = TX["vectors"]["encode"]


@pytest.mark.parametrize("case", ENCODE, ids=lambda c: c["name"])
def test_decode_valid_tx(case: dict[str, Any]) -> None:
    raw = bytes.fromhex(case["tx_hex"])
    tx = decode_signed_tx(raw)
    body = case["body"]
    assert tx.version == body["version"] == 2
    assert tx.chain_id == body["chain_id"] == TX["vectors"]["chain_id"]
    assert tx.nonce == int(body["nonce"])
    assert tx.fee == int(body["fee"])
    assert tx.expires_at_ms == int(body["expires_at_ms"])
    assert tx.memo == bytes.fromhex(body["memo"])
    assert tx.signature.hex() == case["signature"]
    assert tx.body_bytes.hex() == case["body_hex"]
    assert tx.sender_account_id.hex() == case["sender_account_id"]
    assert account_id_from_pubkey(tx.sender_pubkey).hex() == case["sender_account_id"]
    # R-1/R-2: both identifiers derived from the bytes; the YapChain one equals the vector
    assert tx.ids.yap_tx_id == case["tx_id"] == yap_tx_id(raw)
    assert tx.ids.cometbft_tx_hash == hashlib.sha256(raw).hexdigest() == cometbft_tx_hash(raw)
    assert tx.ids.yap_tx_id != tx.ids.cometbft_tx_hash
    p = body["payload"]
    if p["type"] == "transfer":
        assert isinstance(tx.payload, TransferPayload)
        assert tx.payload.to_account_id.hex() == p["to"]
        assert tx.payload.amount == int(p["amount"])
    elif p["type"] == "burn":
        assert isinstance(tx.payload, BurnPayload)
        assert tx.payload.amount == int(p["amount"])
    else:
        assert isinstance(tx.payload, ClaimPayload)
        a = p["attestation"]
        assert tx.payload.issuer_id == a["issuer_id"]
        assert tx.payload.achievement_id == a["achievement_id"]
        assert tx.payload.subject.hex() == a["subject"]
        assert tx.payload.claim_id.hex() == a["claim_id"]
        assert tx.payload.issuer_signature.hex() == p["issuer_signature"]


@pytest.mark.parametrize("case", TX["vectors"]["decode_invalid"], ids=lambda c: c["name"])
def test_decode_invalid_tx(case: dict[str, Any]) -> None:
    with pytest.raises(DecodeError) as e:
        decode_signed_tx(bytes.fromhex(case["hex"]))
    assert e.value.kind == case["error"]


def _intended(case: dict[str, Any], hrp: str = "tyap", **over: Any) -> IntendedTx:
    b = case["body"]
    p = b["payload"]
    fields: dict[str, Any] = {
        "chain_id": b["chain_id"],
        "sender": encode_address(hrp, bytes.fromhex(case["sender_account_id"])),
        "nonce": int(b["nonce"]),
        "fee": int(b["fee"]),
        "expires_at_ms": int(b["expires_at_ms"]),
        "payload_type": p["type"],
        "amount": int(p.get("amount", 0)),
        "recipient": encode_address(hrp, bytes.fromhex(p["to"])) if p["type"] == "transfer" else None,
        "memo": bytes.fromhex(b["memo"]),
    }
    fields.update(over)
    return IntendedTx(**fields)


PARAMS = ChainParams(min_fee=1000, account_creation_fee=1_000_000, max_memo_bytes=1024, max_tx_ttl_ms=2**63,
                     max_tx_bytes=1 << 20)  # fmt: skip


@pytest.mark.parametrize(
    "case", [c for c in ENCODE if c["body"]["payload"]["type"] != "claim"], ids=lambda c: c["name"]
)
def test_verifier_accepts_exact_vector(case: dict[str, Any]) -> None:
    verify_signed_tx(bytes.fromhex(case["tx_hex"]), _intended(case), hrp="tyap", params=PARAMS)


@pytest.mark.parametrize(
    ("field", "value"),
    [("chain_id", "yapchain-testnet-3"), ("nonce", 1), ("fee", 1001), ("expires_at_ms", 101), ("amount", 1),
     ("memo", b"x"), ("payload_type", "burn")],
)  # fmt: skip
def test_verifier_names_each_mismatch(field: str, value: Any) -> None:
    case = next(c for c in ENCODE if c["name"] == "transfer")
    with pytest.raises(SignedTxMismatch) as e:
        verify_signed_tx(bytes.fromhex(case["tx_hex"]), _intended(case, **{field: value}), hrp="tyap", params=PARAMS)
    stem = "payload" if field == "payload_type" else field.split("_", maxsplit=1)[0]
    assert any(stem in f for f in e.value.fields)


def test_verifier_mismatch_sender_recipient_and_limits() -> None:
    case = next(c for c in ENCODE if c["name"] == "transfer")
    raw = bytes.fromhex(case["tx_hex"])
    other = encode_address("tyap", bytes(32))
    with pytest.raises(SignedTxMismatch, match="sender"):
        verify_signed_tx(raw, _intended(case, sender=other), hrp="tyap", params=PARAMS)
    with pytest.raises(SignedTxMismatch, match="recipient"):
        verify_signed_tx(raw, _intended(case, recipient=other), hrp="tyap", params=PARAMS)
    small = ChainParams(1000, 1_000_000, 0, 1, 100)
    with pytest.raises(SignedTxMismatch, match="size"):
        verify_signed_tx(raw, _intended(case), hrp="tyap", params=small)
    with pytest.raises(SignedTxMismatch, match="decode"):
        verify_signed_tx(raw + b"\x00", _intended(case), hrp="tyap", params=PARAMS)


def test_claim_decodes_but_is_unsupported_for_the_gateway() -> None:
    case = next(c for c in ENCODE if c["name"] == "claim")
    with pytest.raises(SignedTxMismatch, match="payload"):
        verify_signed_tx(bytes.fromhex(case["tx_hex"]), _intended(case, payload_type="transfer"), hrp="tyap",
                         params=PARAMS)  # fmt: skip


def test_identifier_casing_r1() -> None:
    raw = bytes.fromhex(ENCODE[0]["tx_hex"])
    ids = TxIdentifiers.of(raw)
    assert ids.yap_tx_id == ids.yap_tx_id.lower() and len(ids.yap_tx_id) == 64
    assert ids.cometbft_tx_hash == ids.cometbft_tx_hash.lower() and len(ids.cometbft_tx_hash) == 64
    assert ids.cometbft_tx_hash_upper == ids.cometbft_tx_hash.upper()
    assert ids.matches_cometbft(ids.cometbft_tx_hash_upper)


@pytest.mark.parametrize("case", ADDR["vectors"]["decode"], ids=lambda c: c["name"])
def test_address_decode(case: dict[str, Any]) -> None:
    text = bytes.fromhex(case["input"]).decode("latin-1")
    if case["ok"]:
        aid = decode_address(text, case["expected_hrp"])
        assert aid.hex() == case["account_id"]
        assert encode_address(case["expected_hrp"], aid) == text.lower()
    else:
        with pytest.raises(AddressError) as e:
            decode_address(text, case["expected_hrp"])
        assert e.value.kind == case["error"]


@pytest.mark.parametrize("case", ADDR["vectors"]["keys"], ids=lambda c: c["address"][:12])
def test_address_from_pubkey(case: dict[str, Any]) -> None:
    aid = account_id_from_pubkey(bytes.fromhex(case["pub"]))
    assert aid.hex() == case["account_id"]
    assert encode_address(ADDR["vectors"]["hrp"], aid) == case["address"]


@pytest.mark.parametrize("case", ADDR["vectors"]["system_accounts"], ids=lambda c: c["name"])
def test_system_account_addresses(case: dict[str, Any]) -> None:
    assert encode_address(ADDR["vectors"]["hrp"], bytes.fromhex(case["account_id"])) == case["address"]


@pytest.mark.parametrize("case", BECH["vectors"]["valid"], ids=lambda c: c["text"][:16])
def test_bech32m_valid(case: dict[str, Any]) -> None:
    hrp, data = bech32m_decode(bytes.fromhex(case["input"]).decode("latin-1"))
    assert hrp == case["hrp"]
    assert data == case["data"]


@pytest.mark.parametrize("case", BECH["vectors"]["invalid"], ids=lambda c: f"{c['error']}:{c['input'][:12]}")
def test_bech32m_invalid(case: dict[str, Any]) -> None:
    with pytest.raises(AddressError):
        bech32m_decode(bytes.fromhex(case["input"]).decode("latin-1"))
