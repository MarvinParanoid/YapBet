"""Stream A (M1.5) units and database checks: the RU/EN template catalogue and renderer (parity, fixed subjects, the
code never in a subject, the file sink renders), the device label, the isolation of development and test facilities
from production, the retention of the authentication tables and the monthly IP-hash keys (T-PRV-24, auth tables)."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.identity.a_support import FIREFOX_LINUX, production_app, start_login
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import World
from yapbet.db.tx import transaction
from yapbet.identity import ip_hashing, retention
from yapbet.identity.user_agent import summarize
from yapbet.notifications import templates
from yapbet.notifications.sinks import FileSink, make_sink

SRC = Path(__file__).resolve().parents[2] / "src" / "yapbet"
SAMPLE = {"to": "a@example.org", "code": "12345678", "link": "https://yapbet.test/auth/verify#t=abc",
          "expires_at": "2026-12-02T10:00:00.000000Z", "device": "Firefox on Linux", "name": "Laptop",
          "new_email_hint": "n***@example.org", "effective_at": "2026-12-05T10:00:00.000000Z", "until": "",
          "ticket": "T-1"}  # fmt: skip
pytestmark = pytest.mark.db
AUTH_TEMPLATES = {"login_code", "signup_code", "login_suspended", "step_up_code"}


# --- templates ---------------------------------------------------------------------------------------------------------


def test_templates_exist_in_both_locales_with_the_same_placeholders() -> None:
    cat = templates.catalogue()
    names = templates.names()
    assert names >= AUTH_TEMPLATES
    for name in names:
        en, ru = cat[(name, "en")], cat[(name, "ru")]
        assert en.placeholders == ru.placeholders, name
        assert en.group == ru.group
        assert en.subject != ru.subject  # translated


def test_subjects_are_fixed_and_codes_stay_in_the_body() -> None:
    for name in templates.names():
        if templates.catalogue()[(name, "en")].group not in {"auth", "account"}:
            continue  # stream C's wallet templates have their own payloads and tests
        for locale in templates.LOCALES:
            subject, body = templates.render(name, locale, SAMPLE)
            assert "12345678" not in subject and "1234 5678" not in subject and "$" not in subject
            assert "<" not in body and "http://" not in body  # plain text, no third-party links or tracking
    subject, body = templates.render("login_code", "ru", SAMPLE)
    assert subject == "Код входа в YapBet" and "1234 5678" in body and SAMPLE["link"] in body
    assert templates.render("login_code", "de", SAMPLE)[0] == "Your YapBet sign-in code"  # en fallback
    assert "further notice" in templates.render("account_suspended", "en", SAMPLE)[1]
    with pytest.raises(templates.TemplateError):
        templates.render("login_code", "en", {"to": "x"})  # a missing placeholder never sends a half mail
    with pytest.raises(templates.TemplateError):
        templates.render("no_such_template", "en", SAMPLE)


def test_every_template_the_identity_code_enqueues_exists() -> None:
    used: set[str] = set()
    for path in (SRC / "identity").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.keyword) and node.arg == "template" and isinstance(node.value, ast.Constant):
                used.add(str(node.value.value))
    text = (SRC / "identity" / "login.py").read_text(encoding="utf-8")
    used |= set(re.findall(r'"(login_[a-z_]+|signup_code)"', text)) - {"login_request"}
    assert used and used <= templates.names(), used - templates.names()


def test_file_sink_renders_through_the_catalogue(tmp_path: Path) -> None:
    sink = FileSink(tmp_path)
    sink.send("k1", "EMAIL", "step_up_code", {"to": "a@example.org", "locale": "ru", "code": "87654321",
                                              "expires_at": "2026-12-02T10:00:00.000000Z"})  # fmt: skip
    sink.send("k2", "EMAIL", "t", {"to": "a@example.org"})  # a test probe without a template
    lines = [json.loads(x) for x in (tmp_path / "outbox.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines[0]["subject"] == "Код подтверждения YapBet" and "8765 4321" in lines[0]["body"]
    assert "8765" not in lines[0]["subject"] and lines[1]["rendered"] is None


def test_development_mail_sink_is_refused_in_production(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not available in production"):
        make_sink("file", tmp_path, production=True)


# --- device label ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("ua", "label"), [
    (FIREFOX_LINUX, "Firefox on Linux"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36 "
     "Edg/129.0", "Edge on Windows"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
     "Mobile/15E148 Safari/604.1", "Safari on iOS"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36",
     "Chrome on macOS"),
    ("something odd/1.0", "Other browser"),
    ("", None),
    (None, None),
])  # fmt: skip
def test_device_label_is_browser_and_os_family_only(ua: str | None, label: str | None) -> None:
    out = summarize(ua)
    assert out == label
    assert out is None or (len(out) <= 100 and not re.search(r"\d", out))


# --- isolation of development and test facilities ----------------------------------------------------------------------


def test_production_has_no_test_routes_and_no_test_modules_load(world: World) -> None:
    """The software authenticator, mail readers, factories and the test clock live under ``tests/``: the application
    with the passkey and enrolment modules loads none of them (``cbor2`` is py_webauthn's own runtime dependency;
    ``yapbet`` never imports it, ``test_m15_foundation``)."""
    app = production_app(world)
    paths = {getattr(r, "path", "") for r in app.routes}
    assert not [p for p in paths if p.startswith("/api/v1/_t") or "/test/" in p]
    code = ("import sys, yapbet.api.app, yapbet.identity.passkeys, yapbet.identity.staff_passkeys, "
            "yapbet.notifications.templates; "
            "bad = [m for m in sys.modules if m.split('.')[0] in {'tests', 'pytest', '_pytest'}]; print(bad)")  # fmt: skip
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True,
                         cwd=str(SRC.parents[1]))  # fmt: skip
    assert out.stdout.strip() == "[]", out.stdout + out.stderr


# --- retention of the auth tables and the IP-hash keys (T-PRV-24, stream A part) ---------------------------------------


def _counts(world: World) -> dict[str, Any]:
    return {t: world.scalar(f"SELECT count(*) FROM {t}")
            for t in ("login_request", "user_session", "webauthn_challenge")}  # fmt: skip


def test_t_prv_24_auth_tables_are_purged_at_their_periods_idempotently(world: World,
                                                                       maintenance_pool: Any) -> None:  # fmt: skip
    m = world.sign_up()
    start_login(world, world.client(), m.email)  # an unconsumed login request
    m.post("/api/v1/auth/passkeys/authentication/begin", {"purpose": "STEP_UP"}, key=False)  # a challenge
    assert m.post("/api/v1/auth/logout", key=False).status_code == 204  # a revoked session
    live = world.log_in(m.email)
    before = _counts(world)

    def run() -> retention.Report:
        with maintenance_pool.connection() as conn, conn.transaction():
            conn.execute("SET search_path = yapbet")
            return retention.run(conn)

    assert run() == retention.Report(0, 0, 0, 0)  # nothing is due yet
    world.clock.advance(15 * 60 + 24 * 3600 + 1)  # 24 h after the login requests expired
    rep = run()
    assert rep.login_requests == before["login_request"] and rep.challenges == before["webauthn_challenge"]
    assert rep.sessions == 0  # revoked one day ago: kept 30 days
    world.clock.advance(30 * 86_400)
    rep = run()
    assert rep.sessions >= 1
    assert world.scalar("SELECT count(*) FROM user_session WHERE revoked_at IS NULL AND user_id = %s",
                        (live.user_id,)) == 1  # the live session (not expired: idle 14 days moved by use) stays  # fmt: skip
    assert run() == retention.Report(0, 0, 0, 0)  # idempotent


def test_sec_al3_ip_hash_keys_are_monthly_and_destroyed_after_two_months(world: World,
                                                                          maintenance_pool: Any) -> None:  # fmt: skip
    with transaction(world.pool, strict_lock_order=True) as tx:
        first = ip_hashing.ip_hash(tx, "192.0.2.1")
        assert first == ip_hashing.ip_hash(tx, "192.0.2.1") and len(first or b"") == 16
        assert ip_hashing.ip_hash(tx, None) is None
    for days in (40, 40):
        world.clock.advance(days * 86_400)
        with transaction(world.pool, strict_lock_order=True) as tx:
            assert ip_hashing.ip_hash(tx, "192.0.2.1") != first  # a new month, a new key
    with maintenance_pool.connection() as conn, conn.transaction():
        conn.execute("SET search_path = yapbet")
        destroyed = ip_hashing.destroy_expired(conn)
    assert destroyed >= 1
    assert world.scalar("SELECT count(*) FROM ip_hash_key WHERE key IS NOT NULL") <= 2
    assert world.scalar("""SELECT count(*) FROM ip_hash_key WHERE key IS NULL
                              AND month = (SELECT min(month) FROM ip_hash_key)""") == 1  # fmt: skip
