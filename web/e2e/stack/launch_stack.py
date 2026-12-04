"""Production-like stack for e2e/launch.spec.ts: an EMPTY database brought up with the real CLIs, e-mail through the real
`smtp` outbox sink into a local SMTP test relay (no file sink), no seeded data.

Steps (each a real command; the test clock below is the only test-only object, it may be advanced by the spec):
  1. yapbet-migrate bootstrap --mode STANDALONE      roles, schema owner (no gateway login)
  2. yapbet-migrate upgrade                          all revisions
  3. (test only) install yapbet.test_clock           lets the spec advance time for eligibility and dispute windows
  4. yapbet-admin init-mode --mode STANDALONE --issuance-cap 10000000000      the production cap, 10,000 YAP
  5. yapbet-admin register-log-key                   the community-log signing key
  6. yapbet-admin bootstrap-ledger                   singleton ledger accounts
  7. yapbet-admin create-staff --role OPERATOR       the first operator (no grantor)
  8. yapbet-admin staff-passkey-enrolment            one-time enrolment code for the operator's first passkey
  9. yapbet-admin publish-grant-policy --operator ... default policy (100 YAP welcome amount); without it grants are paused
then yapbet-api + yapbet-worker with YAPBET_OUTBOX_SINK=smtp and the relay below.  The relay writes every message to
<data>/smtp/messages.jsonl; the spec reads codes from there.  Nothing is funded, issued or granted here.
"""

from __future__ import annotations

import asyncio
import email
import json
import os
import shutil
import signal
import threading
import time
from email import policy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACKEND = Path(os.environ.get("E2E_BACKEND", ROOT / "backend"))
DATA = Path(os.environ.get("E2E_DATA", ROOT / "web" / ".e2e-launch-data"))
ADMIN_URL = os.environ.get("E2E_PG_URL", "postgresql://postgres:alphac-pg@127.0.0.1:55442/postgres")
APP_ORIGIN = os.environ.get("E2E_APP_ORIGIN", "http://localhost:4174")
API_PORT = int(os.environ.get("E2E_API_PORT", "8001"))
SMTP_PORT = int(os.environ.get("E2E_SMTP_PORT", "2525"))
OPERATOR_EMAIL = "operator@launch.test"
CAP_YIP = "10000000000"

os.chdir(BACKEND)
os.sys.path.insert(0, str(BACKEND))

from tests.support import procs  # noqa: E402
from tests.support.procs import spawn, start_api, stop  # noqa: E402
from tests.support.testdb import TEST_CLOCK_SQL, make_cluster  # noqa: E402

PIDFILE = ROOT / "web" / ".e2e-launch-pids"


async def _client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, sink: Path) -> None:
    async def say(line: str) -> None:
        writer.write((line + "\r\n").encode())
        await writer.drain()

    await say("220 launch-relay ESMTP")
    rcpt: list[str] = []
    while True:
        raw = await reader.readline()
        if not raw:
            break
        cmd = raw.decode(errors="replace").strip()
        up = cmd.upper()
        if up.startswith(("EHLO", "HELO")):
            await say("250 launch-relay")
        elif up.startswith("MAIL FROM"):
            rcpt = []
            await say("250 OK")
        elif up.startswith("RCPT TO"):
            rcpt.append(cmd.split(":", 1)[1].strip().strip("<>"))
            await say("250 OK")
        elif up == "DATA":
            await say("354 go ahead")
            lines = []
            while True:
                row = await reader.readline()
                if row in (b".\r\n", b""):
                    break
                lines.append(row[1:] if row.startswith(b"..") else row)
            msg = email.message_from_bytes(b"".join(lines), policy=policy.default)
            body = msg.get_body(preferencelist=("plain",))
            rec = {"to": rcpt, "subject": str(msg["Subject"]), "body": body.get_content() if body else ""}
            with sink.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            await say("250 queued")
        elif up == "QUIT":
            await say("221 bye")
            break
        else:
            await say("250 OK")
    writer.close()


def run_relay(sink: Path) -> None:
    async def main() -> None:
        server = await asyncio.start_server(lambda r, w: _client(r, w, sink), "127.0.0.1", SMTP_PORT)
        async with server:
            await server.serve_forever()

    asyncio.run(main())


def admin(env: dict[str, str], *args: str) -> dict:
    r = procs.run("yapbet-admin", env, *args)
    print(f"$ yapbet-admin {' '.join(args)} -> {r.returncode}", flush=True)
    if r.returncode != 0:
        raise SystemExit(r.stdout + r.stderr)
    return json.loads(r.stdout.strip().splitlines()[-1])


def main() -> int:
    if PIDFILE.exists():
        for line in PIDFILE.read_text().split():
            try:
                os.kill(int(line), signal.SIGTERM)
            except (ProcessLookupError, ValueError):
                pass
        PIDFILE.unlink(missing_ok=True)
        time.sleep(1.5)
    shutil.rmtree(DATA, ignore_errors=True)
    (DATA / "smtp").mkdir(parents=True)
    sink = DATA / "smtp" / "messages.jsonl"
    sink.touch()
    threading.Thread(target=run_relay, args=(sink,), daemon=True).start()

    cluster = make_cluster(ADMIN_URL, DATA / "secrets")
    name = "yb_web_launch"
    cluster.drop_database(name)
    cluster.create_database(name)  # an empty database: the only thing created without a product command
    from tests.support.testdb import TestDatabase  # noqa: PLC0415

    db = TestDatabase(cluster, name)
    admin_pw = cluster.secrets_dir / "admin.password"
    from urllib.parse import urlsplit  # noqa: PLC0415

    admin_pw.write_text((urlsplit(ADMIN_URL).password or "") + "\n", encoding="utf-8")
    admin_pw.chmod(0o600)
    env = db.env(
        standalone=True,
        YAPBET_APP_ORIGIN=APP_ORIGIN,
        YAPBET_WORKER_POLL_SECONDS="1",
        YAPBET_OUTBOX_POLL_SECONDS="1",
        YAPBET_OUTBOX_SINK="smtp",
        YAPBET_SMTP_HOST="127.0.0.1",
        YAPBET_SMTP_PORT=str(SMTP_PORT),
        YAPBET_SMTP_SECURITY="none",
        YAPBET_SMTP_FROM="no-reply@yapbet.test",
    )
    (DATA / "env.json").write_text(json.dumps(env))
    boot_env = {
        **env,
        "YAPBET_BOOTSTRAP_DATABASE_URL": cluster.url("postgres", name),
        "YAPBET_BOOTSTRAP_DATABASE_PASSWORD_FILE": str(admin_pw),
        "YAPBET_BOOTSTRAP_SECRETS_DIR": str(cluster.secrets_dir),
    }
    for args in (("bootstrap", "--mode", "STANDALONE"), ("upgrade",)):
        r = procs.run("yapbet-migrate", boot_env, *args)
        print(f"$ yapbet-migrate {' '.join(args)} -> {r.returncode}", flush=True)
        if r.returncode != 0:
            raise SystemExit(r.stdout + r.stderr)
    with cluster.connect("yapbet_migrator", name, autocommit=True) as conn:
        conn.execute(TEST_CLOCK_SQL)  # test-only: the spec advances this clock
    admin(env, "init-mode", "--mode", "STANDALONE", "--issuance-cap", CAP_YIP)
    admin(env, "register-log-key")
    admin(env, "bootstrap-ledger")
    created = admin(env, "create-staff", "--email", OPERATOR_EMAIL, "--display-name", "Launch Operator", "--role", "OPERATOR")
    enrol = admin(env, "staff-passkey-enrolment", "--operator", created["user_id"], "--staff-user", created["user_id"])
    (DATA / "operator.json").write_text(json.dumps({"email": OPERATOR_EMAIL, "user_id": created["user_id"],
                                                    "enrolment_code": enrol.get("code") or enrol.get("enrolment_code")}))
    # without a published policy welcome amounts stay paused (fail closed); defaults: 100 YAP, 20 per day, 20 per inviter
    admin(env, "publish-grant-policy", "--operator", created["user_id"])
    api = start_api(env, DATA / "api.log", API_PORT)
    worker = spawn("yapbet-worker", env, DATA / "worker.log")
    PIDFILE.write_text(f"{api.popen.pid} {worker.popen.pid}")
    print(f"launch stack ready: api :{API_PORT}, smtp relay :{SMTP_PORT}", flush=True)
    stopping = False

    def term(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, term)
    signal.signal(signal.SIGINT, term)
    try:
        while not stopping and api.popen.poll() is None:
            time.sleep(0.3)
    finally:
        stop(worker)
        stop(api)
        PIDFILE.unlink(missing_ok=True)
        cluster.drop_database(name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
