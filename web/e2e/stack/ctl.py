"""Test control for the web Playwright suite (test environment only; never reachable from a browser).

    ctl.py fund <email> <yap>        credit a member (stand-in for the funding path, as the backend tests do)
    ctl.py clock <seconds>           advance the database test clock (dispute windows, voting deadlines)
    ctl.py now                       print {now_ms}: the database clock (wall time plus every advance), for tests that set dates
    ctl.py staff <email> <name>      create an OPERATOR staff account and print {user_id, enrolment_code}
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
DATA = Path(os.environ.get("E2E_DATA", ROOT / "web" / ".e2e-data"))
os.chdir(BACKEND)
sys.path.insert(0, str(BACKEND))

env = json.loads((DATA / "env.json").read_text())
os.environ.update(env)

import psycopg  # noqa: E402

from tests.support import factories as f  # noqa: E402
from yapbet.config import load_settings  # noqa: E402
from yapbet.db.pool import open_pool  # noqa: E402
from yapbet.db.tx import transaction  # noqa: E402


def _owner_conn() -> psycopg.Connection:
    pw = (DATA / "secrets" / "yapbet_migrator.password").read_text().strip()
    url = env["YAPBET_MIGRATE_DATABASE_URL"]
    return psycopg.connect(url + ("&" if "?" in url else "?") + f"password={pw}", autocommit=True)


def fund(email: str, yap: int) -> None:
    reserve_raw = json.loads((DATA / "reserve.json").read_text())
    reserve = f.Reserve(**reserve_raw)
    settings = load_settings(env)
    assert settings.app_db is not None
    pool = open_pool(settings.app_db, max_size=2, statement_timeout="60s", wait=True)
    owner = _owner_conn()
    try:
        with pool.connection() as c:
            row = c.execute("SELECT id FROM yapbet.app_user WHERE lower(email) = lower(%s)", (email,)).fetchone()
        assert row, f"no user {email}"
        with transaction(pool, strict_lock_order=True) as tx:
            f.credit_member_deposit(tx, owner, reserve, row[0], yap * 1_000_000)
    finally:
        pool.close()
        owner.close()


def clock(seconds: float) -> None:
    with _owner_conn() as c:
        c.execute('UPDATE yapbet.test_clock SET "offset" = "offset" + make_interval(secs => %s)', (seconds,))


def now_ms() -> int:
    with _owner_conn() as c:
        row = c.execute("SELECT (extract(epoch FROM yapbet.yb_now()) * 1000)::bigint").fetchone()
    assert row
    return int(row[0])


def staff(email: str, name: str) -> dict[str, str]:
    def admin(*args: str) -> dict:
        r = subprocess.run([str(BACKEND / ".venv/bin/yapbet-admin"), *args], env={**os.environ}, capture_output=True, text=True, check=False)
        if r.returncode != 0:
            raise SystemExit(r.stdout + r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    # Only the very first operator of a deployment may be created without a grantor; later ones need an active operator.
    with _owner_conn() as c:
        row = c.execute("SELECT user_id FROM yapbet.staff_grant WHERE role = 'OPERATOR' AND revoked_at IS NULL ORDER BY granted_at LIMIT 1").fetchone()
    grantor = str(row[0]) if row else None
    created = admin("create-staff", "--email", email, "--display-name", name, "--role", "OPERATOR", *(["--granted-by", grantor] if grantor else []))
    uid = created["user_id"]
    enrol = admin("staff-passkey-enrolment", "--operator", grantor or uid, "--staff-user", uid)
    return {"user_id": uid, "enrolment_code": enrol.get("code") or enrol.get("enrolment_code") or json.dumps(enrol)}


if __name__ == "__main__":
    cmd, *a = sys.argv[1:]
    if cmd == "fund":
        fund(a[0], int(a[1]))
        print("{}")
    elif cmd == "clock":
        clock(float(a[0]))
        print("{}")
    elif cmd == "now":
        print(json.dumps({"now_ms": str(now_ms())}))
    elif cmd == "staff":
        print(json.dumps(staff(a[0], a[1])))
    else:
        raise SystemExit(f"unknown command {cmd}")
