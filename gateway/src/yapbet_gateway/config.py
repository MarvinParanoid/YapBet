"""Gateway configuration (TOML). In M1.1 signing exists only for dev/test wallets and is refused otherwise.

Dev signing needs ALL of:
  * ``[signing] mode = "dev-test-wallet"``;
  * the environment variable ``YAPBET_GATEWAY_DEV_SIGNING=1``;
  * a marker ``yapbet-test-wallet.json`` (written by ``gateway/localnet/yapchain_localnet.py create``) next to the
    wallet, naming exactly this wallet directory, password file, chain id and genesis hash.
Any other key path is refused: there is no production signing service in M1.1.
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

DEV_SIGNING_ENV = "YAPBET_GATEWAY_DEV_SIGNING"
MARKER_NAME = "yapbet-test-wallet.json"
SIGNING_MODES = ("disabled", "dev-test-wallet")


@dataclass(frozen=True, slots=True)
class SigningConfig:
    mode: str
    wallet_dir: Path | None
    password_file: Path | None
    key_name: str | None


@dataclass(frozen=True, slots=True)
class GatewayConfig:
    chain_id: str
    genesis_hash: str
    rpc_url: str
    lock_path: Path | None
    journal_path: Path
    fee_ceiling: int | None
    signing: SigningConfig
    image: str | None

    @property
    def signing_enabled(self) -> bool:
        return self.signing.mode == "dev-test-wallet"


def load_config(path: Path, *, validate_signing: bool = True) -> GatewayConfig:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e
    base = path.parent
    try:
        net = raw["network"]
        sig = raw.get("signing", {})
        mode = sig.get("mode", "disabled")
        if mode not in SIGNING_MODES:
            raise ConfigError(f"signing.mode must be one of {SIGNING_MODES}; production signing does not exist in M1.1")

        def p(v: str | None) -> Path | None:
            return None if v is None else (base / v).resolve()

        cfg = GatewayConfig(
            chain_id=net["chain_id"],
            genesis_hash=net["genesis_hash"],
            rpc_url=net["rpc_url"],
            lock_path=p(raw.get("pin", {}).get("lock")),
            journal_path=p(raw.get("journal", {}).get("path", "gateway-journal.jsonl")) or base,
            fee_ceiling=raw.get("fees", {}).get("ceiling"),
            signing=SigningConfig(mode, p(sig.get("wallet_dir")), p(sig.get("password_file")), sig.get("key_name")),
            image=raw.get("cli", {}).get("image"),
        )
    except KeyError as e:
        raise ConfigError(f"{path}: missing {e}") from e
    if cfg.signing_enabled and validate_signing:
        check_dev_signing(cfg.signing, cfg.chain_id, cfg.genesis_hash)
    return cfg


def check_dev_signing(s: SigningConfig, chain_id: str, genesis_hash: str) -> None:
    """Refuse every key path that is not a marked localnet test wallet (M1.1)."""
    if os.environ.get(DEV_SIGNING_ENV) != "1":
        raise ConfigError(f"dev signing needs {DEV_SIGNING_ENV}=1 in the environment")
    if s.wallet_dir is None or s.password_file is None or not s.key_name:
        raise ConfigError("dev signing needs signing.wallet_dir, signing.password_file and signing.key_name")
    wallet = s.wallet_dir.resolve()
    marker = wallet.parent / MARKER_NAME
    try:
        m = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"{wallet} is not a marked test wallet ({marker}: {e}); real keys are refused in M1.1") from e
    if Path(m.get("wallet", "")).resolve() != wallet or Path(m.get("password_file", "")).resolve() != (
        s.password_file.resolve()
    ):
        raise ConfigError(f"{marker} does not name this wallet and password file")
    if m.get("chain_id") != chain_id or m.get("genesis_hash") != genesis_hash:
        raise ConfigError(f"{marker} belongs to chain {m.get('chain_id')} / {m.get('genesis_hash')}, not {chain_id}")
    if chain_id.startswith(("yapchain-testnet", "yapchain-mainnet", "yap-mainnet")):
        raise ConfigError(f"dev signing is for localnets only, not {chain_id}")
    if not (wallet / "keys" / f"{s.key_name}.json").exists():
        raise ConfigError(f"no key {s.key_name} in the test wallet")
