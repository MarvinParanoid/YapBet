"""Unit tests: fee ceiling (R-3), journal, F12 exit-code classification, pin file, configuration guard."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from yapbet_gateway.cli import main as cli_main
from yapbet_gateway.cli_bridge import CliBridge, CliBridgeConfig, classify_send, parse_kv
from yapbet_gateway.config import DEV_SIGNING_ENV, MARKER_NAME, SigningConfig, check_dev_signing, load_config
from yapbet_gateway.errors import ConfigError, FeeRejected, JournalError
from yapbet_gateway.fees import FeePolicy
from yapbet_gateway.journal import Journal
from yapbet_gateway.model import ChainParams, SubmitKind
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.signing import SignRequest

PARAMS = ChainParams(min_fee=1000, account_creation_fee=1_000_000, max_memo_bytes=128, max_tx_ttl_ms=3_600_000,
                     max_tx_bytes=4096)  # fmt: skip


# ---------------------------------------------------------------- pin


def test_pin_file(pin: YapChainPin) -> None:
    assert pin.commit == "093927a40d64a2b3f3a22d7591e495cd203cdcec"
    assert pin.repository == "https://github.com/MarvinParanoid/YapChain.git"
    assert pin.protocol_version == 2
    assert pin.params == PARAMS
    assert pin.address_hrp == "tyap"
    for img in pin.images.values():
        assert img.image.startswith("yapbet-pin/")
        assert img.image not in ("yapchain:local", "yapchain-cometbft:local")
        assert img.binaries_sha256
    assert set(pin.images) == {"yapchain", "cometbft"}


# ---------------------------------------------------------------- fees (R-3)


def test_fee_policy_exact_fees() -> None:
    f = FeePolicy.from_params(PARAMS)
    assert f.ceiling == 1_001_000
    assert f.select(False) == 1000
    assert f.select(True) == 1_001_000
    assert f.check(1000, False) == 1000


@pytest.mark.parametrize(("fee", "creates"), [(999, False), (1001, False), (200_000, False), (1_001_000, False),
                                              (1000, True), (1_000_999, True), (1_001_001, True)])  # fmt: skip
def test_fee_policy_rejects(fee: int, creates: bool) -> None:
    with pytest.raises(FeeRejected):
        FeePolicy.from_params(PARAMS).check(fee, creates)


def test_fee_ceiling_below_creation_blocks_creating_transfers() -> None:
    f = FeePolicy.from_params(PARAMS, ceiling=5000)
    assert f.select(False) == 1000
    with pytest.raises(FeeRejected, match="ceiling"):
        f.select(True)
    with pytest.raises(ConfigError):
        FeePolicy.from_params(PARAMS, ceiling=999)


def test_bridge_refuses_fee_above_ceiling_before_running_docker(tmp_path: Path) -> None:
    cfg = CliBridgeConfig("img", "http://127.0.0.1:1", "c-1", tmp_path, tmp_path / "pw", docker="/nonexistent")
    b = CliBridge(cfg, fee_policy=FeePolicy.from_params(PARAMS))
    req = SignRequest("k", "a", "b", 1, 1_001_001, 0, 1, b"", "c-1")
    with pytest.raises(FeeRejected):
        b.sign_transfer(req, tmp_path)
    assert b.calls == []
    with pytest.raises(ValueError, match="fee policy"):
        CliBridge(cfg, fee_policy=None)


# ---------------------------------------------------------------- F12 classification


@pytest.mark.parametrize(
    ("exit_code", "j", "kind"),
    [
        (0, {"status": "accepted_mempool"}, SubmitKind.ACCEPTED),
        (0, {"status": "already_known"}, SubmitKind.ALREADY_KNOWN),
        (0, {"status": "finalized", "height": "7"}, SubmitKind.ALREADY_KNOWN),
        (2, {"status": "rejected", "check_tx_code": "8", "result": "ERR_EXPIRED"}, SubmitKind.REJECTED),
        (2, {"status": "rejected", "check_tx_code": "10", "result": "ERR_NONCE"}, SubmitKind.REJECTED),
        (2, {"status": "not_accepted"}, SubmitKind.REJECTED),
        (6, {"error": "cannot connect", "exit_code": 6}, SubmitKind.DEFINITELY_NOT_SENT),
        (7, {}, SubmitKind.UNKNOWN),
        (8, {"status": "unknown"}, SubmitKind.UNKNOWN),
        (8, {"status": "already_known", "execution": "unknown"}, SubmitKind.UNKNOWN),
        (9, {"status": "finalized_failed"}, SubmitKind.UNKNOWN),
        (10, {"error": "chain", "exit_code": 10}, SubmitKind.DEFINITELY_NOT_SENT),
        (5, {}, SubmitKind.UNKNOWN),
        (1, {}, SubmitKind.DEFINITELY_NOT_SENT),
        (-1, {}, SubmitKind.UNKNOWN),
    ],
)
def test_classify_send(exit_code: int, j: dict[str, object], kind: SubmitKind) -> None:
    out = classify_send(exit_code, j)
    assert out.kind is kind
    assert out.chain_mismatch == (exit_code == 10)
    if kind is SubmitKind.REJECTED and "check_tx_code" in j:
        assert out.code == int(str(j["check_tx_code"]))


def test_parse_kv_is_diagnostic_only() -> None:
    assert parse_kv("nonce: 3\nfee: 0.001000 YAP (1000 yip)\nnoise") == {"nonce": "3", "fee": "0.001000 YAP (1000 yip)"}


# ---------------------------------------------------------------- journal


def _attempt(tx: bytes, n: int = 0) -> dict[str, object]:
    from yapbet_gateway.hashing import TxIdentifiers

    ids = TxIdentifiers.of(tx)
    return {"tx_hex": tx.hex(), "yap_tx_id": ids.yap_tx_id, "cometbft_tx_hash": ids.cometbft_tx_hash, "nonce": n}


def test_journal_append_read_chain(tmp_path: Path) -> None:
    p = tmp_path / "j.jsonl"
    j = Journal(p)
    j.append("attempt", _attempt(b"\x01\x02"))
    j.append("state", {"yap_tx_id": "x", "state": "BROADCAST"})
    j.append("halt", {"sender": "s", "reason": "r"})
    assert oct(p.stat().st_mode & 0o777) == "0o600"
    j2 = Journal(p)
    assert [e.kind for e in j2.entries()] == ["attempt", "state", "halt"]
    assert j2.attempt_bytes(str(_attempt(b"\x01\x02")["yap_tx_id"])) == b"\x01\x02"
    lines = p.read_bytes().splitlines()
    assert json.loads(lines[1])["prev"] == j2.entries()[0].line_sha256


def test_journal_rejects_wrong_identifiers_and_tampering(tmp_path: Path) -> None:
    p = tmp_path / "j.jsonl"
    j = Journal(p)
    bad = _attempt(b"\x01")
    bad["yap_tx_id"] = "0" * 64
    with pytest.raises(JournalError):
        j.append("attempt", bad)
    j.append("attempt", _attempt(b"\x01"))
    j.append("attempt", _attempt(b"\x02", 1))
    text = p.read_text().replace('"nonce":0', '"nonce":5')  # an earlier line: its successor's prev breaks
    p.write_text(text)
    with pytest.raises(JournalError, match="chain"):
        Journal(p)


def test_journal_torn_tail(tmp_path: Path) -> None:
    p = tmp_path / "j.jsonl"
    Journal(p).append("attempt", _attempt(b"\x01"))
    with p.open("ab") as f:
        f.write(b'{"seq":1,"prev":"')
    with pytest.raises(JournalError, match="torn"):
        Journal(p)
    j = Journal(p, cut_torn_tail=True)
    assert j.torn_tail is not None
    assert len(j.entries()) == 1
    j.append("attempt", _attempt(b"\x02", 1))
    assert len(Journal(p).entries()) == 2


# ---------------------------------------------------------------- dev signing guard (M1.1: no real keys)


def _wallet(tmp_path: Path, chain: str = "yapbet-localnet-1", genesis: str = "ab" * 32) -> SigningConfig:
    w = tmp_path / "wallet"
    (w / "keys").mkdir(parents=True)
    (w / "keys" / "alice.json").write_text("{}")
    pw = tmp_path / "wallet.password"
    pw.write_text("x")
    marker = {"wallet": str(w), "password_file": str(pw), "chain_id": chain, "genesis_hash": genesis}
    (tmp_path / MARKER_NAME).write_text(json.dumps(marker))
    return SigningConfig("dev-test-wallet", w, pw, "alice")


def test_dev_signing_accepts_only_marked_test_wallet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = _wallet(tmp_path)
    monkeypatch.delenv(DEV_SIGNING_ENV, raising=False)
    with pytest.raises(ConfigError, match=DEV_SIGNING_ENV):
        check_dev_signing(s, "yapbet-localnet-1", "ab" * 32)
    monkeypatch.setenv(DEV_SIGNING_ENV, "1")
    check_dev_signing(s, "yapbet-localnet-1", "ab" * 32)
    with pytest.raises(ConfigError, match="belongs to chain"):
        check_dev_signing(s, "yapbet-localnet-2", "ab" * 32)
    with pytest.raises(ConfigError, match="no key"):
        check_dev_signing(SigningConfig(s.mode, s.wallet_dir, s.password_file, "bob"), "yapbet-localnet-1", "ab" * 32)
    other = tmp_path / "real"
    other.mkdir()
    with pytest.raises(ConfigError, match="not a marked test wallet"):
        check_dev_signing(SigningConfig(s.mode, other / "w", s.password_file, "alice"), "yapbet-localnet-1", "ab" * 32)


def test_dev_signing_refused_for_public_networks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DEV_SIGNING_ENV, "1")
    s = _wallet(tmp_path, chain="yapchain-testnet-2")
    with pytest.raises(ConfigError, match="localnets only"):
        check_dev_signing(s, "yapchain-testnet-2", "ab" * 32)


def _config(tmp_path: Path, mode: str) -> Path:
    s = _wallet(tmp_path)
    cfg = tmp_path / "gw.toml"
    cfg.write_text(
        f'[network]\nchain_id = "yapbet-localnet-1"\ngenesis_hash = "{"ab" * 32}"\nrpc_url = "http://127.0.0.1:1"\n'
        f'[signing]\nmode = "{mode}"\nwallet_dir = "{s.wallet_dir}"\npassword_file = "{s.password_file}"\n'
        'key_name = "alice"\n'
    )
    return cfg


def test_config_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DEV_SIGNING_ENV, "1")
    with pytest.raises(ConfigError, match="production signing"):
        load_config(_config(tmp_path / "a", "production"))
    assert not load_config(_config(tmp_path / "b", "disabled")).signing_enabled
    assert load_config(_config(tmp_path / "c", "dev-test-wallet")).signing_enabled


def test_serve_refuses_without_dev_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M1.2: the signing service starts only with a marked dev/test wallet, the dev-signing switch and a database
    configuration; every refusal exits 2 before anything is signed or connected."""
    monkeypatch.setenv(DEV_SIGNING_ENV, "1")
    monkeypatch.delenv("YAPBET_GATEWAY_DATABASE_URL", raising=False)
    assert cli_main(["serve", "--config", str(_config(tmp_path / "a", "disabled"))]) == 2
    assert cli_main(["serve", "--config", str(_config(tmp_path / "b", "dev-test-wallet"))]) == 2  # no database
    monkeypatch.delenv(DEV_SIGNING_ENV)
    assert cli_main(["serve", "--config", str(_config(tmp_path / "c", "dev-test-wallet"))]) == 2


def test_no_env_leak() -> None:
    assert os.environ.get(DEV_SIGNING_ENV) in (None, "0", "1")
