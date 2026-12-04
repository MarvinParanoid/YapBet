"""The mode at process level (docs/spec/standalone-contract.md §1, §4): configuration asserts the stored mode and never
selects it; a missing row, a mismatch or a chain variable in a STANDALONE deployment stops api, worker and admin; the admin
commands that exist in one mode only are refused in the other; the worker schedules no chain job in STANDALONE; the whole
bootstrap sequence works end to end (``yapbet-migrate bootstrap --mode`` without a gateway login, ``init-mode``, ``bootstrap-ledger``,
``issue-internal-currency``, a worker invariant check that passes)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from tests.support import procs
from tests.support.testdb import Cluster, TestDatabase, free_port, fresh_database
from yapbet.db.pool import open_pool
from yapbet.worker.main import Worker

pytestmark = [pytest.mark.db, pytest.mark.slow]

FAST_WORKER = {
    "YAPBET_WORKER_POLL_SECONDS": "0.1",
    "YAPBET_WORKER_HEARTBEAT_SECONDS": "0.2",
    "YAPBET_OUTBOX_POLL_SECONDS": "0.1",
    "YAPBET_CHAIN_POLL_SECONDS": "0.1",
}


@pytest.fixture
def started() -> Iterator[list[procs.Proc]]:
    running: list[procs.Proc] = []
    yield running
    for p in running:
        procs.stop(p)


def _refused(script: str, env: dict[str, str], *args: str) -> dict[str, Any]:
    result = procs.run(script, env, *args, timeout=60)
    assert result.returncode == 2, result.stdout + result.stderr
    line: dict[str, Any] = json.loads(result.stderr.strip().splitlines()[-1])
    assert line["event"] == "startup.refused"
    return line


@pytest.mark.parametrize("script", ["yapbet-api", "yapbet-worker"])
def test_a_process_refuses_to_start_on_a_mismatched_or_missing_mode(
    script: str, standalone_db: TestDatabase, cluster: Cluster, empty_db: TestDatabase
) -> None:
    mismatch = _refused(script, standalone_db.env(YAPBET_DEPLOYMENT_MODE="YAPCHAIN_BACKED"))
    assert "records STANDALONE" in mismatch["message"]
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    missing = _refused(script, empty_db.env(standalone=True))
    assert "no deployment mode is recorded" in missing["message"]
    bad = _refused(script, standalone_db.env(standalone=True, YAPBET_DEPLOYMENT_MODE="HYBRID"))
    assert "STANDALONE or YAPCHAIN_BACKED" in bad["message"]


@pytest.mark.parametrize("script", ["yapbet-api", "yapbet-worker", "yapbet-admin"])
def test_a_standalone_process_refuses_a_chain_variable(script: str, standalone_db: TestDatabase) -> None:
    for variable, value in (
        ("YAPBET_DEPOSIT_CODE_KEY_FILE", str(standalone_db.cluster.deposit_code_key_file)),
        ("YAPBET_FUNDING_ADDRESSES", "tyap1qq"),
        ("YAPBET_GRANT_FUNDING_MEMO", "grant"),
        ("YAPBET_GATEWAY_DEV_SIGNING", "1"),
    ):
        env = standalone_db.env(standalone=True, **{variable: value})
        args = ("invariant-check",) if script == "yapbet-admin" else ()
        result = procs.run(script, env, *args, timeout=60)
        assert result.returncode == 2, (variable, result.stdout + result.stderr)
        assert "a STANDALONE deployment has no chain" in result.stderr and variable in result.stderr


def test_standalone_production_needs_the_assertion_and_no_deposit_key(standalone_db: TestDatabase) -> None:
    """In production the mode must be asserted; a STANDALONE one is not asked for ``k_deposit`` (it has no deposits),
    while a BACKED one still is (unchanged)."""
    from dataclasses import replace  # noqa: PLC0415

    from yapbet.config import ConfigError, Environment, load_settings, require_app_secrets  # noqa: PLC0415

    base = replace(load_settings(standalone_db.env(standalone=True)), environment=Environment.PRODUCTION)
    complete = replace(base, min_age_explicit=True, log_signing_key_file=Path("/x"), member_id_key=b"k" * 32)
    complete = replace(complete, session_key=b"s" * 32, terms_version="2026-12", outbox_sink="smtp")
    complete = replace(complete, audit_head_dir=Path("/x"))  # M1.9: production needs the audit-head target and smtp
    require_app_secrets(replace(complete, deployment_mode="STANDALONE", deposit_code_keys=()))  # nothing missing
    with pytest.raises(ConfigError, match="YAPBET_DEPLOYMENT_MODE"):
        require_app_secrets(replace(complete, deployment_mode=None, deposit_code_keys=()))
    with pytest.raises(ConfigError, match="YAPBET_DEPOSIT_CODE_KEY_FILE"):
        require_app_secrets(replace(complete, deployment_mode="YAPCHAIN_BACKED", deposit_code_keys=()))


def test_the_api_process_serves_capabilities_in_both_modes(
    standalone_db: TestDatabase, db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    sa = procs.start_api(standalone_db.env(standalone=True), logdir / "sa.log", free_port())
    started.append(sa)
    be = procs.start_api(db.env(YAPBET_DEPLOYMENT_MODE="YAPCHAIN_BACKED"), logdir / "be.log", free_port())
    started.append(be)
    standalone = httpx.get(f"{sa.base_url}/api/v1/capabilities").json()["data"]
    backed = httpx.get(f"{be.base_url}/api/v1/capabilities").json()["data"]
    assert (standalone["mode"], standalone["economy"]["backed"]) == ("STANDALONE", False)
    assert (backed["mode"], backed["economy"]["backed"]) == ("YAPCHAIN_BACKED", True)
    ready = httpx.get(f"{sa.base_url}/readyz")
    assert ready.status_code == 200 and ready.json()["info"]["mode"] == "STANDALONE"
    refused = httpx.get(f"{sa.base_url}/api/v1/chain/status")  # gated before authentication: the mode is public anyway
    assert refused.status_code == 404 and refused.json()["params"]["reason"] == "NOT_AVAILABLE_IN_MODE"


def test_the_admin_commands_of_the_other_mode_are_refused(standalone_db: TestDatabase, db: TestDatabase) -> None:
    sa, be = standalone_db.env(standalone=True), db.env(YAPBET_DEPLOYMENT_MODE="YAPCHAIN_BACKED")
    for command in (
        (
            "register-network",
            "--chain-id",
            "x",
            "--genesis-hash",
            "00" * 32,
            "--min-fee",
            "1",
            "--account-creation-fee",
            "1",
            "--max-memo-bytes",
            "32",
            "--max-tx-ttl-ms",
            "1000",
            "--second-node-threshold",
            "1",
            "--start-height",
            "0",
        ),
        ("register-reserve", "--address", "tyap1qq", "--role", "HOT"),
        ("seal-deposit-codes",),
    ):
        result = procs.run("yapbet-admin", sa, *command)
        assert result.returncode == 3 and "has no chain" in result.stderr, (command, result.stdout + result.stderr)
    result = procs.run("yapbet-admin", be, "issue-internal-currency", "--operator", "00000000-0000-0000-0000-000000000000",
                       "--amount", "1", "--confirm-amount", "1", "--reason", "x" * 30)  # fmt: skip
    assert result.returncode == 3 and "only a STANDALONE deployment issues currency" in result.stderr
    # init-mode on an initialised deployment: refused by a rule (exit 3), whatever the asserted mode
    result = procs.run("yapbet-admin", sa, "init-mode", "--mode", "STANDALONE", "--issuance-cap", "5")
    assert result.returncode == 3 and "already initialised" in result.stderr
    result = procs.run("yapbet-admin", sa, "init-mode", "--mode", "YAPCHAIN_BACKED")
    assert result.returncode == 2 and "YAPBET_DEPLOYMENT_MODE=STANDALONE" in result.stderr


def test_the_standalone_bootstrap_sequence_end_to_end(
    cluster: Cluster, empty_db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    """migrate bootstrap --mode STANDALONE (no gateway login) -> upgrade -> init-mode -> bootstrap-ledger -> staff ->
    issue-internal-currency -> a worker whose first invariant check passes and schedules no chain job."""
    name = empty_db.name
    admin_pw = cluster.secrets_dir / "admin.password"
    admin_pw.write_text(
        (urlsplit(cluster.admin_url).password or "") + "\n", encoding="utf-8"
    )  # the cluster's own superuser password (CI differs from pg-test.sh)
    admin_pw.chmod(0o600)
    env = empty_db.env(
        standalone=True,
        YAPBET_BOOTSTRAP_DATABASE_URL=cluster.url("postgres", name),
        YAPBET_BOOTSTRAP_DATABASE_PASSWORD_FILE=str(admin_pw),
        YAPBET_BOOTSTRAP_SECRETS_DIR=str(cluster.secrets_dir),
    )
    assert procs.run("yapbet-migrate", env, "bootstrap", "--mode", "STANDALONE").returncode == 0
    with cluster.admin() as conn:
        group = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_gateway'").fetchone()
    assert group is not None  # the group role always exists (the schema grants to it)
    assert procs.run("yapbet-migrate", env, "upgrade").returncode == 0
    # no mode yet: the API refuses to start and readiness would fail
    assert "no deployment mode is recorded" in _refused("yapbet-api", env)["message"]
    init = procs.run("yapbet-admin", env, "init-mode", "--mode", "STANDALONE", "--issuance-cap", "5000000000")
    assert init.returncode == 0, init.stderr
    assert json.loads(init.stdout)["issuance_cap"] == "5000000000"
    again = procs.run("yapbet-admin", env, "init-mode", "--mode", "STANDALONE", "--issuance-cap", "5000000000")
    assert again.returncode == 3
    boot = procs.run("yapbet-admin", env, "bootstrap-ledger")
    assert boot.returncode == 0 and set(json.loads(boot.stdout)["singleton_accounts"]) == {
        "OPERATOR_EQUITY", "GRANT_BUDGET", "UNCLAIMED", "OPERATOR_FEES", "ISSUANCE"}  # fmt: skip
    staff = procs.run("yapbet-admin", env, "create-staff", "--email", "ops@example.org", "--display-name", "Ops",
                      "--role", "OPERATOR")  # fmt: skip
    assert staff.returncode == 0, staff.stderr
    operator = json.loads(staff.stdout)["user_id"]
    issued = procs.run("yapbet-admin", env, "issue-internal-currency", "--operator", operator, "--amount", "1000000000",
                       "--confirm-amount", "1000000000", "--reason", "the first grants of the alpha")  # fmt: skip
    assert issued.returncode == 0, issued.stderr
    unconfirmed = procs.run("yapbet-admin", env, "issue-internal-currency", "--operator", operator, "--amount", "5",
                            "--confirm-amount", "6", "--reason", "mismatching confirmation")  # fmt: skip
    assert unconfirmed.returncode == 3 and "--confirm-amount must equal" in unconfirmed.stderr
    prod = procs.run("yapbet-admin", {**env, "YAPBET_ENVIRONMENT": "production"}, "issue-internal-currency",
                     "--operator", operator, "--amount", "5", "--confirm-amount", "5",
                     "--reason", "production must use the API")  # fmt: skip
    assert prod.returncode != 0 and "refused in production" in prod.stderr
    assert json.loads(issued.stdout)["remaining_cap"] == "4000000000"
    over = procs.run("yapbet-admin", env, "issue-internal-currency", "--operator", operator, "--amount", "4000000001",
                     "--confirm-amount", "4000000001", "--reason", "more than the cap allows")  # fmt: skip
    assert over.returncode == 3 and "exceed the issuance cap" in over.stderr
    check = procs.run("yapbet-admin", env, "invariant-check")
    assert check.returncode == 0 and json.loads(check.stdout.strip().splitlines()[-1])["ok"] is True
    worker = procs.spawn("yapbet-worker", {**env, **FAST_WORKER}, logdir / "w.log")
    started.append(worker)
    worker.wait_for_event("invariant_check.passed")
    time.sleep(1.0)  # several chain polls would have happened by now in a BACKED worker
    events = {e.get("event") for e in worker.events()}
    assert not {e for e in events if e and e.startswith(("chain_ingest", "withdrawals"))}
    assert worker.terminate() == 0


class _Spy(Worker):
    calls: list[str]

    def run_chain_ingest(self) -> Any:
        self.calls.append("chain_ingest")
        return None

    def run_withdrawals(self) -> Any:
        self.calls.append("withdrawals")
        return None


def _run_briefly(database: TestDatabase, *, standalone: bool) -> tuple[_Spy, list[str]]:
    from yapbet.config import load_settings  # noqa: PLC0415

    settings = load_settings(database.env(standalone=standalone, **FAST_WORKER))
    pool = open_pool(database.target("app"), max_size=3, wait=True)
    stop = threading.Event()
    try:
        worker = _Spy(settings, pool, None, stop=stop)
        worker.calls = []
        thread = threading.Thread(target=worker.run)
        thread.start()
        time.sleep(1.5)
        stop.set()
        thread.join(timeout=20)
        return worker, worker.calls
    finally:
        pool.close()


def test_the_worker_schedules_chain_jobs_only_in_a_backed_deployment(
    db: TestDatabase, standalone_db: TestDatabase
) -> None:
    sa_worker, sa_calls = _run_briefly(standalone_db, standalone=True)
    assert sa_calls == [] and sa_worker.chain_enabled is False
    assert (sa_worker.funding, sa_worker.sealer, sa_worker.receipts) == (None, None, None)
    be_worker, be_calls = _run_briefly(db, standalone=False)
    assert be_worker.chain_enabled is True and {"chain_ingest", "withdrawals"} <= set(be_calls)


def test_a_worker_without_a_mode_refuses_to_start(cluster: Cluster, empty_db: TestDatabase) -> None:
    from yapbet.config import load_settings  # noqa: PLC0415
    from yapbet.db.deployment import ModeMissingError  # noqa: PLC0415

    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    pool = open_pool(empty_db.target("app"), max_size=2, wait=True)
    try:
        with pytest.raises(ModeMissingError):
            Worker(load_settings(empty_db.env()), pool, None)
    finally:
        pool.close()


def test_a_standalone_database_has_no_gateway_login_unless_a_backed_bootstrap_made_one(
    cluster: Cluster,
) -> None:
    """``bootstrap(mode=STANDALONE)`` skips the gateway login role; the group role exists either way."""
    import psycopg  # noqa: PLC0415

    from yapbet.db.bootstrap import LOGIN_ROLES, bootstrap  # noqa: PLC0415

    assert "yapbet_gateway_login" in LOGIN_ROLES
    with fresh_database(cluster, template=None) as database, database.admin() as conn:
        # inspect what the STANDALONE bootstrap would do without touching the shared cluster roles: the statements issued
        seen: list[str] = []
        real = conn.execute

        def spy(query: Any, params: Any = None, **kw: Any) -> psycopg.Cursor[Any]:
            seen.append(
                str(getattr(query, "as_string", lambda _c: query)(conn)) if not isinstance(query, str) else query
            )
            return real(query, params, **kw)

        conn.execute = spy  # type: ignore[method-assign]
        try:
            bootstrap(conn, mode="STANDALONE")
        finally:
            conn.execute = real  # type: ignore[method-assign]
    assert not any("yapbet_gateway_login" in s for s in seen) and any("yapbet_app_login" in s for s in seen)
