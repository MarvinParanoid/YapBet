"""Load generator of the PRELIMINARY PROXY benchmark (runs OUTSIDE the limited cgroup, in its own container).

One invocation = one phase (login / baseline / burst / stress / chaos / drain) or ``verify``. Each virtual user (VU) is
a seeded member; VUs authenticate through the real e-mail-code flow (the worker delivers the code to the development
file sink, which this process tails), then loop over weighted actions with exponential think time. A clock pump moves
the database test clock (``yapbet.test_clock``) so market/challenge deadlines pass in seconds and the WORKER settles;
a monitor samples worker backlog, database/WAL size, log counters and probes /healthz and /readyz once per second.
Results go to ``/results/<name>.json``. See docs/research/standalone-benchmark.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiohttp
import psycopg

YAP = 1_000_000
ORIGIN = "https://yapbet.test"
SESSION_COOKIE = "__Host-yb_session"
LOGIN_COOKIE = "__Host-yb_login"
STATE_DIR = Path(os.environ.get("BENCH_LG_STATE", "/lgstate"))
RESULTS = Path(os.environ.get("BENCH_RESULTS", "/results"))
SEED = Path(os.environ.get("BENCH_SEED", "/state/seed.json"))
OUTBOX = Path(os.environ.get("BENCH_OUTBOX", "/outbox/outbox.jsonl"))
BASE = os.environ.get("BENCH_BASE", "http://stack:8080")
PG_HOST = os.environ.get("BENCH_PG_HOST", "stack")
CODE_TEMPLATES = ("login_code", "signup_code", "step_up_code")
SETTLED_MARKET = ("SETTLED", "REJECTED")
SPEED = [720.0]  # simulated seconds per real second (clock pump step / interval); set in amain


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def pct(sorted_ms: list[float], p: float) -> float:
    if not sorted_ms:
        return 0.0
    return sorted_ms[min(len(sorted_ms) - 1, int(round(p / 100 * (len(sorted_ms) - 1))))]


def summarize(ms: list[float]) -> dict[str, float]:
    s = sorted(ms)
    return {"n": len(s), "p50": round(pct(s, 50), 1), "p95": round(pct(s, 95), 1), "p99": round(pct(s, 99), 1),
            "mean": round(sum(s) / len(s), 1) if s else 0.0, "max": round(s[-1], 1) if s else 0.0}


# --- metrics -------------------------------------------------------------------------------------------------------------


class Metrics:
    def __init__(self) -> None:
        self.lat: dict[str, list[float]] = defaultdict(list)
        self.stage_lat: dict[int, list[float]] = defaultdict(list)
        self.status: dict[str, Counter[str]] = defaultdict(Counter)
        self.errors: Counter[str] = Counter()
        self.refused: Counter[str] = Counter()
        self.stage_counts: dict[int, Counter[str]] = defaultdict(Counter)
        self.timeline: dict[int, list[float]] = defaultdict(lambda: [0, 0, 0.0, 0.0])  # 5 s buckets
        self.stage = 0

    def record(self, group: str, ms: float, kind: str, label: str) -> None:
        self.lat[group].append(ms)
        self.stage_lat[self.stage].append(ms)
        self.status[group][label] += 1
        sc = self.stage_counts[self.stage]
        sc["n"] += 1
        b = self.timeline[int(time.time() // 5) * 5]
        b[0] += 1
        b[2] += ms
        b[3] = max(b[3], ms)
        if kind == "error":
            self.errors[group] += 1
            sc["errors"] += 1
            b[1] += 1
        elif kind == "refused":
            self.refused[group] += 1
            sc["refused"] += 1


M = Metrics()


# --- world state ---------------------------------------------------------------------------------------------------------


class Clock:
    """Estimate of database time: real time + offset learned from every response's ``server_time``."""

    def __init__(self) -> None:
        self.offset = 0.0

    def learn(self, server_time: str) -> None:
        try:
            dt = datetime.strptime(server_time[:26].rstrip("Z"), "%Y-%m-%dT%H:%M:%S.%f").replace(tzinfo=timezone.utc)
        except ValueError:
            return
        self.offset = dt.timestamp() - time.time()

    def learn_epoch(self, epoch: float) -> None:
        self.offset = epoch - time.time()

    def now(self) -> datetime:
        return datetime.fromtimestamp(time.time() + self.offset, tz=timezone.utc)


CLOCK = Clock()


class World:
    def __init__(self, seed: dict[str, Any]) -> None:
        self.users: list[dict[str, str]] = seed["users"]
        self.communities: dict[str, list[int]] = {c["id"]: c["members"] for c in seed["communities"]}
        self.markets: dict[str, list[dict[str, Any]]] = {c: [] for c in self.communities}
        self.challenges: dict[str, list[dict[str, Any]]] = {c: [] for c in self.communities}
        self.created = Counter()
        self.settled_seen = 0
        self.disabled_new_work = False

    def load(self, path: Path) -> None:
        if path.exists():
            data = json.loads(path.read_text())
            for cid in self.communities:
                self.markets[cid] = data.get("markets", {}).get(cid, [])
                self.challenges[cid] = data.get("challenges", {}).get(cid, [])

    def save(self, path: Path) -> None:
        path.write_text(json.dumps({"markets": self.markets, "challenges": self.challenges}))


# --- outbox (e-mail codes) -----------------------------------------------------------------------------------------------


class Outbox:
    def __init__(self, path: Path) -> None:
        self.path, self.pos = path, 0
        self.codes: dict[str, list[str]] = defaultdict(list)

    async def run(self) -> None:
        while True:
            try:
                with open(self.path, "rb") as f:
                    f.seek(self.pos)
                    data = f.read()
                    cut = data.rfind(b"\n") + 1
                    self.pos += cut
                    for line in data[:cut].splitlines():
                        item = json.loads(line)
                        p = item.get("payload", {})
                        if item.get("channel") == "EMAIL" and item.get("template") in CODE_TEMPLATES and "code" in p:
                            self.codes[str(p["to"]).lower()].append(str(p["code"]))
            except FileNotFoundError:
                pass
            await asyncio.sleep(0.25)

    async def wait(self, email: str, before: int, timeout: float = 30.0) -> str | None:
        end = time.time() + timeout
        while time.time() < end:
            if len(self.codes[email.lower()]) > before:
                return self.codes[email.lower()][-1]
            await asyncio.sleep(0.2)
        return None


# --- HTTP ----------------------------------------------------------------------------------------------------------------


class Http:
    def __init__(self) -> None:
        conn = aiohttp.TCPConnector(limit=0, keepalive_timeout=60)
        self.s = aiohttp.ClientSession(BASE, connector=conn, cookie_jar=aiohttp.DummyCookieJar(),
                                       timeout=aiohttp.ClientTimeout(total=30))

    async def close(self) -> None:
        await self.s.close()


HTTP: Http
OUTBOX_READER = Outbox(OUTBOX)
SESSIONS: dict[str, dict[str, str]] = {}


def cookie_from(resp: aiohttp.ClientResponse, name: str) -> str | None:
    for h in resp.headers.getall("Set-Cookie", []):
        m = re.match(rf"{re.escape(name)}=([^;]*)", h)
        if m:
            return m.group(1)
    return None


async def raw(group: str, method: str, path: str, *, headers: dict[str, str] | None = None, body: Any = None,
              params: dict[str, Any] | None = None, ok: tuple[int, ...] = (), expect_json: bool = True
              ) -> tuple[int, Any, aiohttp.ClientResponse | None]:
    """One timed request; classifies the outcome (2xx ok; ``ok`` codes refused-by-design; everything else error)."""
    t0 = time.perf_counter()
    try:
        async with HTTP.s.request(method, path, headers=headers, json=body, params=params) as resp:
            payload = await resp.read()
            ms = (time.perf_counter() - t0) * 1000
            data: Any = None
            if expect_json and payload[:1] in (b"{", b"["):
                try:
                    data = json.loads(payload)
                except ValueError:
                    data = None
            code = resp.status
            label = str(code)
            if isinstance(data, dict) and code >= 400 and isinstance(data.get("code"), str):
                label += ":" + data["code"]
            kind = "ok" if code < 400 else ("refused" if code in ok else "error")
            if isinstance(data, dict) and isinstance(data.get("server_time"), str):
                CLOCK.learn(data["server_time"])
            M.record(group, ms, kind, label)
            return code, data, resp
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        ms = (time.perf_counter() - t0) * 1000
        M.record(group, ms, "error", "exc:" + type(exc).__name__)
        return 0, None, None


async def login(idx: int, world: World) -> bool:
    user = world.users[idx]
    email = user["email"]
    t0 = time.perf_counter()
    before = len(OUTBOX_READER.codes[email.lower()])
    hdr = {"Origin": ORIGIN}
    code, _, resp = await raw("auth", "POST", "/api/v1/auth/login-requests", headers=hdr, body={"email": email})
    if code != 202 or resp is None:
        return False
    handle = cookie_from(resp, LOGIN_COOKIE)
    otp = await OUTBOX_READER.wait(email, before)
    if otp is None or handle is None:
        M.record("auth", 30000.0, "error", "login:no-code")
        return False
    code, data, resp = await raw("auth", "POST", "/api/v1/auth/login-requests/verify",
                                 headers={**hdr, "Cookie": f"{LOGIN_COOKIE}={handle}"}, body={"code": otp})
    if code != 200 or not isinstance(data, dict) or resp is None:
        return False
    sess = cookie_from(resp, SESSION_COOKIE)
    try:
        csrf = data["data"]["session"]["csrf_token"]
    except (KeyError, TypeError):
        return False
    if sess is None:
        return False
    SESSIONS[str(idx)] = {"cookie": sess, "csrf": csrf}
    M.record("auth_flow_total", (time.perf_counter() - t0) * 1000, "ok", "200")
    return True


class VU:
    def __init__(self, idx: int, world: World, think: list[float], mix: str) -> None:
        self.idx, self.w, self.think, self.mix = idx, world, think, mix
        self.u = world.users[idx]
        self.cid = self.u["community_id"]
        self.mid = self.u["member_id"]

    async def call(self, group: str, method: str, path: str, *, body: Any = None, params: dict[str, Any] | None = None,
                   ok: tuple[int, ...] = (), write: bool | None = None) -> tuple[int, Any]:
        write = method != "GET" if write is None else write
        for attempt in (0, 1):
            s = SESSIONS.get(str(self.idx))
            if s is None and not await login(self.idx, self.w):
                await asyncio.sleep(2)
                return 0, None
            s = SESSIONS[str(self.idx)]
            headers = {"Cookie": f"{SESSION_COOKIE}={s['cookie']}", "Origin": ORIGIN}
            if write:
                headers["X-CSRF-Token"] = s["csrf"]
                headers["Idempotency-Key"] = str(uuid.uuid4())
            code, data, _ = await raw(group, method, path, headers=headers, body=body, params=params, ok=ok)
            if code == 401 and attempt == 0:
                SESSIONS.pop(str(self.idx), None)
                continue
            return code, data
        return 0, None

    # --- actions ---------------------------------------------------------------------------------------------------------
    def open_markets(self, *, not_mine: bool = False) -> list[dict[str, Any]]:
        now = CLOCK.now().timestamp()
        ms = [m for m in self.w.markets[self.cid] if m["close_ts"] > now + 5 * SPEED[0]]
        return [m for m in ms if m["creator"] != self.idx] if not_mine else ms

    async def feed(self) -> None:
        await self.call("feed", "GET", f"/api/v1/communities/{self.cid}/markets", params={"view": "OPEN", "limit": 20})
        if random.random() < 0.5:
            await self.call("feed", "GET", f"/api/v1/communities/{self.cid}/activity", params={"limit": 20})
        if random.random() < 0.3:
            await self.call("feed", "GET", f"/api/v1/communities/{self.cid}/markets", params={"view": "RESOLVED", "limit": 20})
        if random.random() < 0.2:
            await self.call("feed", "GET", f"/api/v1/communities/{self.cid}/log/entries", params={"limit": 20})

    async def read_market(self) -> None:
        pool = self.w.markets[self.cid]
        if not pool:
            return await self.feed()
        m = random.choice(pool[-40:])
        await self.call("market_read", "GET", f"/api/v1/markets/{m['id']}", ok=(404,))
        if random.random() < 0.7:
            await self.call("market_read", "GET", f"/api/v1/markets/{m['id']}/comments", params={"limit": 20}, ok=(404,))
        if random.random() < 0.4:
            await self.call("market_read", "GET", f"/api/v1/markets/{m['id']}/quote",
                            params={"side": random.choice(["YES", "NO"]), "stake": str(random.randint(1, 5) * YAP)},
                            ok=(404, 409, 422))

    async def stake(self) -> None:
        cand = self.open_markets(not_mine=True)
        if not cand:
            return
        m = random.choice(cand)
        await self.call("write_stake", "POST", f"/api/v1/markets/{m['id']}/predictions",
                        body={"side": random.choice(["YES", "NO"]), "stake": str(random.randint(1, 5) * YAP),
                              "influence_declaration": "NO"}, ok=(404, 409, 422))

    async def forecast(self) -> None:
        cand = self.open_markets(not_mine=True)
        if not cand:
            return
        m = random.choice(cand)
        await self.call("write_forecast", "POST", f"/api/v1/markets/{m['id']}/forecast-revisions",
                        body={"probability": random.randint(5, 95), "influence_declaration": "NO"}, ok=(404, 409, 422))

    async def comment(self) -> None:
        pool = self.w.markets[self.cid]
        if not pool:
            return
        m = random.choice(pool[-40:])
        await self.call("write_comment", "POST", f"/api/v1/markets/{m['id']}/comments",
                        body={"text": f"Bench comment {random.randint(0, 10**6)}: my read of this one."}, ok=(404, 409, 422))

    async def create_market(self) -> None:
        if self.w.disabled_new_work:
            return
        now = CLOCK.now().timestamp()
        live = [m for m in self.w.markets[self.cid] if m["close_ts"] > now - 3600]
        if len(live) >= 14:
            return
        close_in = random.uniform(20, 60) * SPEED[0]  # 20-60 real seconds of open time
        close_at = CLOCK.now() + timedelta(seconds=close_in)
        body = {"question": f"Will bench event {random.randint(0, 10**7)} happen?",
                "yes_criteria": "The event is recorded by the source.", "source": "Bench source",
                "close_at": iso(close_at), "resolve_by": iso(close_at + timedelta(days=2)),
                "ambiguity_rule": "INVALID", "prohibited_categories_confirmed": True, "influence_declaration": "NO"}
        code, data = await self.call("write_market_create", "POST", f"/api/v1/communities/{self.cid}/markets",
                                     body=body, ok=(409, 422))
        if code == 201 and isinstance(data, dict):
            m = {"id": data["data"]["market_id"], "creator": self.idx, "close_ts": close_at.timestamp(),
                 "proposed": False}
            self.w.markets[self.cid].append(m)
            self.w.created["market"] += 1
            asyncio.get_running_loop().create_task(market_lifecycle(self.w, m, self.idx))

    async def create_challenge(self) -> None:
        if self.w.disabled_new_work:
            return
        members = [i for i in self.w.communities[self.cid] if i != self.idx]
        opp = random.choice(members)
        live = [c for c in self.w.challenges[self.cid] if c["close_ts"] > CLOCK.now().timestamp() - 3600]
        if len(live) >= 8:
            return
        now = CLOCK.now()
        accept_dl = now + timedelta(seconds=max(900.0, 25 * SPEED[0]))
        close_at = now + timedelta(seconds=max(1800.0, 50 * SPEED[0]))
        body = {"opponent_member_id": self.w.users[opp]["member_id"], "claim": "The bench bus arrives before nine.",
                "yes_criteria": "Timetable record shows arrival before 09:00.", "source": "City transit website",
                "proposer_side": random.choice(["YES", "NO"]), "proposer_stake": str(2 * YAP),
                "asked_stake": str(2 * YAP), "accept_deadline": iso(accept_dl), "close_at": iso(close_at),
                "prohibited_categories_confirmed": True}
        code, data = await self.call("challenge", "POST", f"/api/v1/communities/{self.cid}/challenges", body=body,
                                     ok=(403, 409, 422))
        if code == 201 and isinstance(data, dict):
            c = {"id": data["data"]["challenge_id"], "proposer": self.idx, "opponent": opp,
                 "close_ts": close_at.timestamp()}
            self.w.challenges[self.cid].append(c)
            self.w.created["challenge"] += 1
            asyncio.get_running_loop().create_task(challenge_lifecycle(self.w, c, self.think, self.mix))

    async def inbox(self) -> None:
        await self.call("notifications_tasks", "GET", "/api/v1/users/me/tasks", params={"limit": 20})
        code, data = await self.call("notifications_tasks", "GET", "/api/v1/users/me/notifications", params={"limit": 20})
        if random.random() < 0.4 and code == 200:
            await self.call("notifications_tasks", "POST", "/api/v1/users/me/notifications/read",
                            body={"up_to": iso(CLOCK.now())})

    async def wallet(self) -> None:
        await self.call("wallet", "GET", "/api/v1/users/me/wallet")
        if random.random() < 0.5:
            await self.call("wallet", "GET", "/api/v1/users/me/predictions", params={"limit": 20})

    async def settled_read(self) -> None:
        pool = [m for m in self.w.markets[self.cid] if m.get("proposed")]
        if not pool:
            return await self.feed()
        m = random.choice(pool[-30:])
        await self.call("settlement_read", "GET", f"/api/v1/markets/{m['id']}/settlement", ok=(404, 409))

    async def spa(self) -> None:
        await raw("static", "GET", "/", expect_json=False)
        for asset in ASSETS:
            await raw("static", "GET", asset, expect_json=False)

    async def run(self) -> None:
        mix = {"feed": 22, "read_market": 18, "stake": 14, "forecast": 8, "comment": 8, "create_market": 3,
               "create_challenge": 3, "inbox": 10, "wallet": 5, "settled_read": 5, "spa": 1}
        acts = list(mix)
        weights = list(mix.values())
        await asyncio.sleep(random.random() * 2)
        if random.random() < 0.5:
            await self.spa()
        while True:
            act = random.choices(acts, weights)[0]
            try:
                await getattr(self, act)()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a harness bug must not kill the phase
                M.record("harness_exception", 0.0, "error", type(exc).__name__)
            await asyncio.sleep(min(random.expovariate(1 / max(self.think[0], 0.01)), self.think[0] * 5))


ASSETS: list[str] = []


async def market_lifecycle(w: World, m: dict[str, Any], creator: int) -> None:
    """The creator (resolver) proposes the outcome once the worker has closed the market; the worker settles it after
    the dispute window with nobody disputing (settlement on silence)."""
    vu = VU(creator, w, [1.0], "")
    try:
        while CLOCK.now().timestamp() < m["close_ts"] + SPEED[0]:
            await asyncio.sleep(2)
        for _ in range(200):
            code, _ = await vu.call("resolution", "POST", f"/api/v1/markets/{m['id']}/resolution",
                                    body={"outcome": random.choice(["YES", "NO"]),
                                          "evidence": [{"kind": "NOTE", "text": "Bench: the source shows the result."}]},
                                    ok=(409,))
            if code == 201:
                m["proposed"] = True
                return
            if code not in (409, 0):
                return
            await asyncio.sleep(4)
    except asyncio.CancelledError:
        pass


async def challenge_lifecycle(w: World, c: dict[str, Any], think: list[float], mix: str) -> None:
    proposer, opp = VU(c["proposer"], w, [1.0], ""), VU(c["opponent"], w, [1.0], "")
    fate = random.random()
    try:
        if fate < 0.25:
            await asyncio.sleep(random.uniform(2, 8))
            await opp.call("challenge", "POST", f"/api/v1/challenges/{c['id']}/decline", ok=(409, 422))
            c["proposed"] = True  # nothing more to do
            return
        if fate < 0.5:
            c["proposed"] = True  # ignored: the worker expires it at the accept deadline
            return
        await asyncio.sleep(random.uniform(2, 8))
        code, q = await opp.call("challenge", "GET", f"/api/v1/challenges/{c['id']}/quote",
                                 params={"amount": str(2 * YAP)}, ok=(409, 422))
        if code != 200 or not isinstance(q, dict):
            c["proposed"] = True
            return
        terms = q["data"]["terms"]
        code, _ = await opp.call("challenge", "POST", f"/api/v1/challenges/{c['id']}/acceptance",
                                 body={"amount": str(2 * YAP), "terms": terms}, ok=(409, 422))
        if code != 200:
            c["proposed"] = True
            return
        c["accepted"] = True
        await challenge_finish(w, c)
    except asyncio.CancelledError:
        pass


async def challenge_finish(w: World, c: dict[str, Any]) -> None:
    """After acceptance: the proposer proposes the outcome once the worker closed the challenge; 60 % confirmed by the
    opponent, otherwise the worker settles on silence. Also resumes leftovers of an earlier phase."""
    proposer, opp = VU(c["proposer"], w, [1.0], ""), VU(c["opponent"], w, [1.0], "")
    try:
        while CLOCK.now().timestamp() < c["close_ts"] + SPEED[0]:
            await asyncio.sleep(2)
        for _ in range(100):
            code, _ = await proposer.call("challenge", "POST", f"/api/v1/challenges/{c['id']}/outcome-proposal",
                                          body={"outcome": random.choice(["YES", "NO"]),
                                                "evidence": [{"kind": "LINK", "url": "https://transit.example/log"}]},
                                          ok=(409, 422))
            if code == 200:
                c["proposed"] = True
                break
            if code not in (409, 422, 0):
                c["proposed"] = True
                return
            await asyncio.sleep(4)
        else:
            return
        if random.random() < 0.6:
            await asyncio.sleep(random.uniform(1, 6))
            await opp.call("challenge", "POST", f"/api/v1/challenges/{c['id']}/confirmation", ok=(409, 422))
    except asyncio.CancelledError:
        pass


# --- background tasks ----------------------------------------------------------------------------------------------------


class Ops:
    """Superuser connection used ONLY for: the clock pump, the monitor and verify (never by the application)."""

    def __init__(self) -> None:
        self.conn: psycopg.Connection[Any] | None = None

    def get(self) -> psycopg.Connection[Any]:
        if self.conn is None or self.conn.closed:
            self.conn = psycopg.connect(host=PG_HOST, dbname="yapbet", user="postgres",
                                        password=os.environ["BENCH_PG_ADMIN_PASSWORD"], connect_timeout=3,
                                        autocommit=True, application_name="bench-ops")
            self.conn.execute("SET search_path = yapbet")
        return self.conn

    def q(self, sql: str, *args: Any) -> list[tuple[Any, ...]]:
        try:
            return self.get().execute(sql, args or None).fetchall()  # type: ignore[arg-type]
        except psycopg.Error:
            try:
                if self.conn is not None:
                    self.conn.close()
            finally:
                self.conn = None
            raise


OPS = Ops()


async def clock_pump(step: float, every: float) -> None:
    while True:
        await asyncio.sleep(every)
        try:
            rows = await asyncio.to_thread(
                OPS.q, 'UPDATE test_clock SET "offset" = "offset" + make_interval(secs => %s) RETURNING extract(epoch FROM yb_now())', step)
            CLOCK.learn_epoch(float(rows[0][0]))
        except Exception:  # noqa: BLE001 - PostgreSQL may be down during a restart experiment
            pass


MON_SQL = {
    "markets_due": """SELECT count(*), coalesce(max(extract(epoch FROM yb_now() - next_due_at)), 0)
                        FROM market WHERE status NOT IN ('SETTLED','REJECTED') AND next_due_at <= yb_now()""",
    "challenges_due": """SELECT count(*), coalesce(max(extract(epoch FROM yb_now() - next_due_at)), 0)
                           FROM challenge WHERE next_due_at IS NOT NULL AND next_due_at <= yb_now()""",
    "market_status": "SELECT status, count(*) FROM market GROUP BY 1",
    "challenge_status": "SELECT status, count(*) FROM challenge GROUP BY 1",
    "outbox_pending": "SELECT count(*), coalesce(max(extract(epoch FROM clock_timestamp() - created_at)), 0) FROM outbox_message WHERE sent_at IS NULL AND dead_at IS NULL",
    "jobs_due": "SELECT count(*) FROM job WHERE done_at IS NULL AND due_at <= yb_now()",
    "db": """SELECT pg_database_size('yapbet'), (SELECT coalesce(sum(size), 0) FROM pg_ls_waldir()),
                    pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0'), (SELECT count(*) FROM pg_stat_activity WHERE datname = 'yapbet'),
                    (SELECT xact_commit FROM pg_stat_database WHERE datname = 'yapbet'),
                    (SELECT deadlocks FROM pg_stat_database WHERE datname = 'yapbet'),
                    (SELECT temp_bytes FROM pg_stat_database WHERE datname = 'yapbet')""",
    "heartbeat": "SELECT worker_id, extract(epoch FROM started_at), extract(epoch FROM beat_at) FROM worker_heartbeat",
}


async def monitor(out: list[dict[str, Any]], interval: float = 5.0) -> None:
    while True:
        row: dict[str, Any] = {"t": time.time()}
        try:
            def poll() -> dict[str, Any]:
                r: dict[str, Any] = {}
                for k, sql in MON_SQL.items():
                    r[k] = [list(x) for x in OPS.q(sql)]
                return r

            row.update(await asyncio.to_thread(poll))
        except Exception as exc:  # noqa: BLE001
            row["error"] = type(exc).__name__
        try:
            row["logbytes"] = json.loads(Path("/state/logbytes.json").read_text())
        except (OSError, ValueError):
            pass
        out.append(row)
        await asyncio.sleep(interval)


async def probes(out: list[dict[str, Any]]) -> None:
    """1 Hz /healthz (API process alive) and /readyz (API + database) through Caddy, with latency."""
    while True:
        t = time.time()
        row: dict[str, Any] = {"t": t}
        for name, path in (("healthz", "/healthz"), ("readyz", "/readyz")):
            t0 = time.perf_counter()
            try:
                async with HTTP.s.get(path, timeout=aiohttp.ClientTimeout(total=3)) as r:
                    await r.read()
                    row[name] = r.status
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                row[name] = 0
            row[name + "_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        out.append(row)
        await asyncio.sleep(max(0.0, 1.0 - (time.time() - t)))


# --- phases --------------------------------------------------------------------------------------------------------------


async def run_stages(world: World, stages: list[tuple[float, int, float]], mix: str, max_users: int) -> list[dict[str, Any]]:
    think = [3.0]
    running: dict[int, asyncio.Task[None]] = {}
    stage_log: list[dict[str, Any]] = []
    for n, (dur, vus, th) in enumerate(stages):
        M.stage = n
        think[0] = th
        vus = min(vus, max_users)
        for i in range(vus):
            if i not in running:
                running[i] = asyncio.create_task(VU(i, world, think, mix).run())
        for i in [i for i in running if i >= vus]:
            running.pop(i).cancel()
        stage_log.append({"stage": n, "t_start": time.time(), "duration_s": dur, "vus": vus, "think_s": th})
        await asyncio.sleep(dur)
        stage_log[-1]["t_end"] = time.time()
    for t in running.values():
        t.cancel()
    await asyncio.gather(*running.values(), return_exceptions=True)
    return stage_log


async def login_phase(world: World, n_users: int, parallel: int) -> None:
    sem = asyncio.Semaphore(parallel)

    async def one(i: int) -> None:
        async with sem:
            for _ in range(3):
                if await login(i, world):
                    return

    await asyncio.gather(*(one(i) for i in range(n_users)))


async def drain_phase(world: World, step_every: float, max_wait: float) -> dict[str, Any]:
    """No new work; the clock keeps moving until every market/challenge is terminal and the worker backlog is zero."""
    world.disabled_new_work = True
    end = time.time() + max_wait
    last: dict[str, Any] = {}
    while time.time() < end:
        try:
            m = await asyncio.to_thread(OPS.q, "SELECT count(*) FROM market WHERE status NOT IN ('SETTLED','REJECTED')")
            c = await asyncio.to_thread(OPS.q, "SELECT count(*) FROM challenge WHERE status IN ('OPEN','ACCEPTED','CLOSED','PROPOSED','DISPUTED')")
            last = {"markets_open": m[0][0], "challenges_open": c[0][0]}
            if m[0][0] == 0 and c[0][0] == 0:
                break
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(3)
    return {**last, "waited_s": round(max_wait - (end - time.time()), 1)}


def verify() -> dict[str, Any]:
    """Settlement correctness after a run: ledger invariants (accounting §7), exactly-one-settlement, stuck items."""
    from yapbet.ledger.invariants import violations  # noqa: PLC0415

    out: dict[str, Any] = {}
    with psycopg.connect(host=PG_HOST, dbname="yapbet", user="postgres", password=os.environ["BENCH_PG_ADMIN_PASSWORD"],
                         autocommit=True) as conn:
        conn.execute("SET search_path = yapbet")
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            found = violations(conn)
        out["invariant_violations"] = {k: str(v) for k, v in found.items()}
        out["markets_by_status"] = dict(conn.execute("SELECT status, count(*) FROM market GROUP BY 1").fetchall())
        out["challenges_by_status"] = dict(conn.execute("SELECT status, count(*) FROM challenge GROUP BY 1").fetchall())
        out["markets_stuck_due"] = conn.execute(
            "SELECT count(*) FROM market WHERE status NOT IN ('SETTLED','REJECTED') AND next_due_at <= yb_now()").fetchone()[0]  # type: ignore[index]
        out["settlements_total"] = conn.execute("SELECT count(*) FROM settlement").fetchone()[0]  # type: ignore[index]
        out["settled_markets_without_settlement_row"] = conn.execute(
            """SELECT count(*) FROM market m WHERE m.status = 'SETTLED'
                  AND NOT EXISTS (SELECT 1 FROM settlement s WHERE s.market_id = m.id)""").fetchone()[0]  # type: ignore[index]
        out["duplicate_market_settlements"] = conn.execute(
            "SELECT count(*) FROM (SELECT market_id FROM settlement WHERE market_id IS NOT NULL GROUP BY 1 HAVING count(*) > 1) x").fetchone()[0]  # type: ignore[index]
        out["jobs_not_done_due"] = conn.execute("SELECT count(*) FROM job WHERE done_at IS NULL AND due_at <= yb_now()").fetchone()[0]  # type: ignore[index]
        out["outbox_dead"] = conn.execute("SELECT count(*) FROM outbox_message WHERE dead_at IS NOT NULL").fetchone()[0]  # type: ignore[index]
        out["outbox_pending"] = conn.execute("SELECT count(*) FROM outbox_message WHERE sent_at IS NULL AND dead_at IS NULL").fetchone()[0]  # type: ignore[index]
        out["members_negative_balance"] = conn.execute(
            "SELECT count(*) FROM ledger_account WHERE kind = 'MEMBER' AND balance < 0").fetchone()[0]  # type: ignore[index]
        out["ok"] = (not found and out["duplicate_market_settlements"] == 0
                     and out["settled_markets_without_settlement_row"] == 0 and out["members_negative_balance"] == 0)
    return out


def parse_stages(spec: str) -> list[tuple[float, int, float]]:
    out = []
    for part in spec.split(","):
        d, v, t = part.split(":")
        out.append((float(d), int(v), float(t)))
    return out


async def amain(args: argparse.Namespace) -> int:
    global HTTP, ASSETS
    RESULTS.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if args.name == "verify":
        res = {"name": "verify", "t": time.time(), **verify()}
        (RESULTS / "verify.json").write_text(json.dumps(res, indent=1, default=str))
        print(json.dumps(res, default=str))
        return 0 if res["ok"] else 1
    seed = json.loads(SEED.read_text())
    world = World(seed)
    world.load(STATE_DIR / "world.json")
    sess_path = STATE_DIR / "sessions.json"
    if sess_path.exists():
        SESSIONS.update(json.loads(sess_path.read_text()))
    try:
        CLOCK.learn_epoch(float((await asyncio.to_thread(OPS.q, "SELECT extract(epoch FROM yb_now())"))[0][0]))
    except Exception:  # noqa: BLE001
        pass
    SPEED[0] = args.clock_step / args.clock_every if args.clock_step > 0 else SPEED[0]
    HTTP = Http()
    try:
        html = (Path(__file__).with_name("index.html")).read_text()
        ASSETS = ["/" + a.lstrip("./") for a in re.findall(r'(?:src|href)="(\./assets/[^"]+)"', html)]
    except OSError:
        ASSETS = []
    tasks = [asyncio.create_task(OUTBOX_READER.run())]
    mon: list[dict[str, Any]] = []
    prb: list[dict[str, Any]] = []
    tasks += [asyncio.create_task(monitor(mon)), asyncio.create_task(probes(prb))]
    if args.clock_step > 0:
        tasks.append(asyncio.create_task(clock_pump(args.clock_step, args.clock_every)))
    # resume the lifecycles of items left over by a previous phase
    for cid, ms in world.markets.items():
        for m in ms:
            if not m.get("proposed"):
                tasks.append(asyncio.create_task(market_lifecycle(world, m, m["creator"])))
    for cid, cs in world.challenges.items():
        for c in cs:
            if c.get("accepted") and not c.get("proposed"):
                tasks.append(asyncio.create_task(challenge_finish(world, c)))
    t_start = time.time()
    extra: dict[str, Any] = {}
    stage_log: list[dict[str, Any]] = []
    if args.name == "login":
        await login_phase(world, min(args.users, len(world.users)), args.login_parallel)
        stage_log = [{"stage": 0, "t_start": t_start, "t_end": time.time(), "vus": args.users}]
    elif args.name == "drain":
        extra["drain"] = await drain_phase(world, args.clock_every, args.duration)
    else:
        stage_log = await run_stages(world, parse_stages(args.stages), args.mix, min(args.users, len(world.users)))
    t_end = time.time()
    if args.name != "drain":
        world.disabled_new_work = True
        await asyncio.sleep(args.settle_tail)  # let in-flight lifecycles finish their last calls
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    world.save(STATE_DIR / "world.json")
    sess_path.write_text(json.dumps(SESSIONS))
    await HTTP.close()
    total_n = sum(len(v) for g, v in M.lat.items() if g != "auth_flow_total")
    errs = sum(M.errors.values())
    res = {
        "name": args.name, "t_start": t_start, "t_end": t_end, "args": vars(args), "stages": stage_log,
        "requests": total_n, "errors": errs, "refused": sum(M.refused.values()),
        "error_rate": round(errs / total_n, 5) if total_n else 0.0,
        "rps": round(total_n / max(t_end - t_start, 1e-9), 2),
        "groups": {g: {**summarize(v), "errors": M.errors[g], "refused": M.refused[g], "status": dict(M.status[g])}
                   for g, v in sorted(M.lat.items())},
        "per_stage": {str(s): {**summarize(M.stage_lat[s]), **{k: v for k, v in M.stage_counts[s].items()}}
                      for s in sorted(M.stage_lat)},
        "timeline_5s": [{"t": k, "n": v[0], "errors": v[1], "mean_ms": round(v[2] / v[0], 1) if v[0] else 0, "max_ms": round(v[3], 1)}
                        for k, v in sorted(M.timeline.items())],
        "created": dict(world.created), "monitor": mon, "probes": prb, **extra,
    }
    (RESULTS / f"{args.name}.json").write_text(json.dumps(res, default=str))
    try:
        os.chown(RESULTS / f"{args.name}.json", int(os.environ.get("HOST_UID", "0")), int(os.environ.get("HOST_GID", "0")))
    except OSError:
        pass
    print(f"{args.name}: {total_n} requests, {errs} errors, {res['rps']} rps")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("name", help="login|baseline|burst|stress|chaos|drain|verify (also the result file name)")
    ap.add_argument("--stages", default="60:20:3", help="duration:vus:think_seconds,... (comma separated stages)")
    ap.add_argument("--users", type=int, default=120, help="seeded users available (VU i = user i)")
    ap.add_argument("--clock-step", type=float, default=3600.0, help="simulated seconds added per pump (0 = off)")
    ap.add_argument("--clock-every", type=float, default=5.0, help="real seconds between pumps")
    ap.add_argument("--duration", type=float, default=300.0, help="drain: maximum wait")
    ap.add_argument("--login-parallel", type=int, default=8)
    ap.add_argument("--settle-tail", type=float, default=3.0)
    ap.add_argument("--mix", default="default")
    args = ap.parse_args()
    if args.name == "verify":
        return asyncio.run(amain(args))
    return asyncio.run(amain(args))


if __name__ == "__main__":
    sys.exit(main())
