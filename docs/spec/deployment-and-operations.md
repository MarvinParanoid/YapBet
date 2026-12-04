# Deployment and Operations (Closed Alpha)

Status: **REVISED (M0.5.1, YapChain-first), awaiting owner acceptance**. Refines the M0.3
[deployment proposal](../architecture/deployment.md) for the closed alpha on **native YapChain testnet YAP**
([YapChain-first](../architecture/yapchain-first.md), Model A). It is written for **one operator** running a closed
alpha of a handful of communities of 2–30 members (REQ-N9). Nothing here is a performance or availability
guarantee; what will be measured is listed in §12. Secrets, keys and backup security:
[auth and security §8.4, §9](auth-and-security.md#84-chain-gateway-isolation). Data retention:
[privacy requirements](privacy-requirements.md).

M0.5.1 adds three components to the M0.5 stack: **YapBet's own YapChain full node** (§3a), the **chain gateway**
(§3b) with the reserve and anchor keys, and the **network identity** configuration (§3c), together with chain
monitoring (§6), chain runbooks (§11a) and resource notes (§12). YapChain facts are read from the YapChain
repository (operations guide `docs/operations.md`, CLI guide `docs/cli-network.md`; read-only, at the commit named in
[YapChain-first §1](../architecture/yapchain-first.md#1-yapchain-capabilities-inspected-read-only)).

## 1. Choices

| # | Topic | Choice | Alternatives | Why |
|---|---|---|---|---|
| OPS-1 | Packaging | **Docker Compose v2** on one VPS, or two (§2.1) | systemd units without containers; Kubernetes (rejected) | one file describes the stack; identical topology in CI E2E, staging and production; image digests pin everything; YapChain ships its node as Compose services too |
| OPS-2 | Reverse proxy and TLS | **Caddy 2** with automatic ACME (Let's Encrypt, ZeroSSL fallback) | nginx + certbot | automatic certificate renewal and OCSP stapling with no cron; already assumed by M0.3 and [auth and security](auth-and-security.md) |
| OPS-3 | Database | **PostgreSQL 18** (the major is fixed in M1.1; the image is pinned by digest) | — | D17 |
| OPS-4 | Backups and PITR | **pgBackRest** (full + WAL archive, two repositories: local and off-site, client-side encryption) | WAL-G; Barman | built-in `verify`, `check`, `info`, time-based retention, repository encryption, parallel restore and well-documented PITR; one tool for both repositories |
| OPS-5 | Evidence files backup | **restic** to the same off-site provider, encrypted | rclone crypt | deduplicating, encrypted, `restic check` for verification |
| OPS-6 | Monitoring | **Prometheus + Alertmanager** on the host (internal network only) **plus one external dead-man's switch** | Uptime Kuma; hosted monitoring (sends operational data to a third party) | rules as code in the repository; alerts by email; the external heartbeat catches "the whole host is down" |
| OPS-7 | Email | **transactional provider with an EU data region, tracking disabled** — owner decision with legal review (§10) | own SMTP on the VPS | deliverability of login links from a fresh VPS IP is unreliable |
| OPS-8 | YapChain node | **YapBet's own non-validator full node** (`yapd` + CometBFT, YapChain's own images and tooling, pinned commit), full-history profile (§3a) | a third-party RPC endpoint (rejected: REQ-N11 — RPC answers are not verifiable, there is no light client); a validator (rejected: validator duties and keys do not belong to an application operator) | the gateway and watcher trust only answers from a node YapBet controls |
| OPS-9 | Chain gateway | **separate container `gateway`** with its own uid, DB role and credentials; the only holder of the hot reserve and anchor keys; alpha phase 1 uses the pinned YapChain CLI as signing and serialization bridge (§3b) | signing inside the API (rejected: REQ-B8 separation, SEC-GW1); Python re-implementation of YapChain serialization (rejected in [YapChain-first §5.1](../architecture/yapchain-first.md#51-boundary)) | keys and signing are isolated from everything that serves members |

## 2. Topology

```mermaid
flowchart LR
  U[Browser] -->|443 TLS| C
  WL[Member's own wallet<br/>YapChain CLI / YapWallet] -->|public endpoints of the testnet| NET
  subgraph VPS[VPS — Docker Compose]
    C[caddy<br/>TLS, static SPA, /api proxy,<br/>security headers, rate limits]
    A[api<br/>FastAPI]
    W[worker<br/>advance_due, outbox, heads,<br/>invariant_check, retention, season_finalise,<br/>reserve_report]
    G[gateway<br/>obligations → intents, CLI bridge,<br/>chain_watcher, reserve_reconcile, anchor<br/>hot + anchor keys]
    P[(postgres<br/>volume pgdata)]
    B[pgbackrest]
    R[restic]
    M[prometheus + alertmanager]
    E[(evidence volume)]
  end
  subgraph NODE[Node host — same VPS or a second VPS, §2.1]
    N[yapd + CometBFT<br/>non-validator full node<br/>RPC on the private interface only]
  end
  C --> A
  A --> P
  W --> P
  G --> P
  G -->|private RPC| N
  N <-->|P2P 26656| NET[(YapChain testnet:<br/>validators, other nodes)]
  G -.->|DEP-4 large deposits| N2[Second independent node]
  P -->|WAL| B
  B -->|encrypted| O[(Off-site object storage)]
  R -->|encrypted| O
  W -->|API| X[Email provider]
  M -->|alerts| X
  M -->|heartbeat| D[External dead-man's switch]
```

| Service | Image | Network | Published ports | Notes |
|---|---|---|---|---|
| `caddy` | official, pinned digest | `edge`, `app` | **80, 443** only | serves `web/` static build; `/api/*` and `/.well-known/yapbet/keys.json` → `api:8000` |
| `api` | built in CI | `app`, `db` | none | non-root uid; read-only root filesystem; evidence volume read-write; **no access to any YapChain key, keystore or node RPC** (SEC-GW3) |
| `worker` | same image, different command | `app`, `db` | none | exactly one instance in the alpha |
| `migrate` | same image, one-shot | `db` | none | runs migrations as the owner role during deployment only (SEC-DB1) |
| `gateway` | built in CI from the YapBet gateway package **plus the `yap` binary copied from the pinned YapChain image** and checked against YapChain's `SHA256SUMS` | `db`, `chain` | **none** | own uid (`yapbet-gw`), DB role `yapbet_gateway` (SEC-DB3), read-only root filesystem, a small writable volume for CLI scratch files; keys mounted only here (§9); no HTTP endpoint (SEC-GW3); exactly one instance (a second instance is a misconfiguration, §3b) |
| `yapd`, `cometbft` (node) | YapChain's `yapchain` and `yapchain-cometbft` images at the pinned commit, by digest | `chain` (RPC), host P2P | **26656/tcp** (P2P) only if inbound peers are wanted; **26657 (RPC) never published** | YapChain's own Compose files and `yapnode.py` (`init --role full`, `configure --genesis … --genesis-sha256 … --peer …`); resource limits `YAPD_MEM_LIMIT`, `COMETBFT_MEM_LIMIT`, `*_CPUS` set from §12 measurements |
| `postgres` | official, pinned digest | `db` (internal: true) | **none** | data on volume `pgdata`; `initdb --data-checksums` |
| `pgbackrest` | built from the pinned release | `db` | none | |
| `restic` | official, pinned digest | none (egress only) | none | |
| `prometheus`, `alertmanager`, `node-exporter`, `postgres-exporter` | official, pinned digests | `mon`, `db`, `chain` (exporters only) | none | chain metrics come from the gateway's internal metrics port; node metrics per YapChain's operations guide (storage metrics, `yapnode.py status`) |

Host baseline: a current Debian stable or Ubuntu LTS with automatic security updates; SSH with keys only, no root
login; host firewall allowing 22 (restricted to the operator's addresses where possible), 80, 443 and, on the node
host, 26656 if inbound P2P is enabled; Docker-published ports bypass the host firewall, so rules are placed in
`DOCKER-USER` as YapChain's operations guide requires; `chrony` for time (TIME-5; NTP is mandatory for YapChain
nodes as well); Docker log driver `local` with size caps; full-disk encryption if the provider offers it.
Membership in the `docker` group is root-equivalent and is given only to the operator. Region: chosen after legal
review (REQ-N8).

### 2.1 Placement of the node

| Option | Pros | Cons | When |
|---|---|---|---|
| **A. Everything on one VPS** | one host to secure, back up and monitor; gateway ↔ node over a Docker network | the node's memory, page cache (LMDB and CometBFT data live in the OS page cache) and disk growth compete with PostgreSQL; a budget VPS class (≈ 2–4 GB RAM) **may not fit** node + application — not measured | only if the M1.11 measurement shows headroom (§12) |
| **B. Second small VPS for the node** | isolates node resources and disk growth; the node host holds **no keys** and no personal data | a second host; gateway ↔ node RPC crosses hosts and must be private and authenticated (WireGuard or an SSH tunnel; never plain RPC over the internet), because a forged RPC answer could fake a deposit | default if A does not fit |

The gateway always runs next to the database (same host as PostgreSQL), never on the node host: keys stay with
the component that needs them, and the node host can be rebuilt from public data.

## 3. PostgreSQL

| Setting | Value | Reason |
|---|---|---|
| Data checksums | on (initdb) | detect storage corruption (T9) |
| `wal_level` | `replica` | PITR |
| `archive_mode` / `archive_command` | `on` / `pgbackrest --stanza=yapbet archive-push %p` | continuous archiving |
| `archive_timeout` | `60s` | bounds data loss after a host loss to about a minute of committed transactions if the off-site push keeps up (to be measured, §12) |
| `fsync`, `full_page_writes`, `synchronous_commit` | `on` | correctness over latency (REQ-N1); a lost commit of a gateway intent is recoverable only by chain reconciliation (§11a.5) |
| `timezone` | `UTC` | |
| Roles | owner (migrations), app (no DDL, append-only grants), **gateway** (`yapbet_gateway`, "requests in, results out", SEC-DB3), maintenance (retention), backup, exporter (`pg_monitor`) | [auth §8.2](auth-and-security.md#82-database-roles) |
| Connections | pool sizes fixed in configuration; `max_connections` sized from M1.11 measurements | — |

## 3a. YapChain full node

| Item | Rule |
|---|---|
| Role | non-validator **full node** (`yapnode.py init --role full`), synced from genesis by blocksync (state sync is off in YapChain); it serves RPC to the gateway only and relays the gateway's transactions; it never signs blocks and holds no YapBet key |
| Version | the YapChain commit pinned in `ops/yapchain.lock` (the same pin as CI, [test strategy §2.4](test-strategy.md#24-chain-test-environments)); it must match the network's protocol version (`yapchain-testnet-2` = protocol v2, storage schema 2). A node of the wrong protocol version cannot open its data directory or follow the chain; the gateway's network-identity check (§3c) is the second line of defence |
| Storage profile | **full history**: `tx_index.indexer = "kv"`, ABCI responses kept (YapChain operations guide §16.7, "full node" profile). The gateway's lookup by `tx_id`, `block_results` and the watcher need them; disabling them breaks REQ-W2/W7 on this node |
| Consensus profile | the network's heartbeat (`create_empty_blocks_interval`, `5m` in the supported v2 profile) and the configuration rules C1–C3 enforced by YapChain's tooling; YapBet does not change node defaults |
| Disk | **must be measured on the target network** (§12). Known inputs, all from YapChain's own measurements on other hosts and workloads, not YapBet's: per-block growth under YapChain's soak load, a fixed CometBFT WAL of 1 GiB, and an LMDB map whose 16 GiB default is **address space, not disk** (operations guide §15–§16). YapChain's provisional full-node profile (2 vCPU, 4 GB RAM, 40–80 GB SSD) is the starting point, not a YapBet claim. Disk alerts (§6) follow YapChain's storage metrics and runbooks (MAP_FULL, disk full: operations guide §16.4–§16.5) |
| Memory | YapChain reports container memory without the OS page cache, which grows with the database (operations guide §15); YapBet measures the node's real footprint next to PostgreSQL before choosing §2.1 A or B |
| Backups | the node's data is **not** in YapBet's backups: it is public, re-derivable from the network and contains nothing YapBet needs to restore. Optional node snapshots (YapChain operations guide §11) only shorten a resync; resync time from genesis on the real network is unmeasured and is measured in M1.11 |
| Second node (DEP-4) | deposits above the DEP-4 threshold are confirmed by a second node that does not share YapBet's failure modes (SEC-GW9). Who operates it is an owner decision (OPS-D8); until it exists, large deposits above the DEP-4 threshold stay `SEEN` and are not credited; staff confirmation is **not** a substitute for independent second-node verification, and any temporary alternative needs explicit owner approval |
| Exposure | RPC (26657) bound to the private interface; P2P (26656) outbound always, inbound optional; no explorer, faucet or wallet RPC is served to members from this node in the alpha (members' wallets use the testnet's public endpoints) |

## 3b. Chain gateway

| Item | Rule |
|---|---|
| Process | its own container and uid `yapbet-gw` (SEC-GW1); reads obligations, writes intents and chain facts ([state machines §11](domain-state-machines.md#11-yap-flows-deposits-withdrawals-chain-intents-grants)); jobs `gateway_outbox`, `chain_watcher`, `reserve_reconcile`, `anchor` run here; `reserve_report` is signed by the worker with the log-signing key from gateway-written facts |
| Signing bridge (alpha phase 1) | the pinned `yap` CLI as a subprocess: offline signing with explicit `--nonce --fee --expires --chain-id` and `--out`, `network send` of stored bytes, `network tx` / `wait`, `network query account` / `chain` / `block`, `--json` output; the CLI's `unknown` (exit code 8) is mapped to intent `UNKNOWN`, never to a failure. The CLI's JSON schema and exit codes are not yet a published contract (proposal X2 of the [ecosystem dependencies](../plans/ecosystem-dependencies.md)); the gateway checks the CLI version against the pin at start |
| Later bridge | a C++ service on the YapChain SDK after M2.8.5 (P2 unless the SDK is ready before the alpha); the database contract does not change |
| Keys mounted | **only into `gateway`, read-only**: hot reserve keystore + passphrase file; anchor keystore + passphrase file (SEC-GW2, SEC-YK5). The cold reserve key is **never** on any host (§11a.3). The faucet key is never held by YapBet. The log-signing key and HMAC keys are **not** mounted into the gateway. A mandatory deployment acceptance requirement (§3b.2) |
| Limits | own configuration file (per-user rolling limit, review threshold, hot cap, hot floor) re-checked before every signature (SEC-GW4) |
| Single instance | the gateway refuses to start if another instance holds its advisory lock; nonce allocation per sender is serialised in the database |
| Start-up | (1) network identity (§3c); (2) key files present, `0400`, owned by `yapbet-gw`; (3) CLI binary hash and version equal the pin; (4) no sender in `HALTED`, otherwise start in halted mode (watcher and reconciliation only, no signing); (5) resume every intent at its recorded step ([state machines §11.3](domain-state-machines.md#113-chain-obligation-and-intent-gateway)) |
| Reconcile mode | after a database restore, a network-identity change or an operator command: watcher and reconciliation run, **no signing**, `withdrawals_frozen` stays set until reconciliation is clean (§7.3, §11a.5) |
| Own node or database unavailable | at start: the process keeps running **not ready**, retries the start-up with backoff and signs, broadcasts and records nothing until the start-up check has passed; after start: no decision while the node does not answer, not ready (§3b.1) |

### 3b.1 Gateway supervisor behaviour (M1.3, implemented)

`yapbet-gateway serve` (code: `gateway/src/yapbet_gateway/service/supervisor.py`) treats an unreachable own node at
start as a condition to wait for, not as a reason to exit, and keeps every other start-up failure fail-closed.

| Situation | Behaviour |
|---|---|
| Own node unreachable at start (`ChainUnavailable`: connection refused, timeout, no or malformed answer) | the **whole** start-up is retried after 1, 2, 4, 8, 16, 30, 30, … s (capped exponential backoff: `[service] startup_backoff_initial_seconds` = 1, `startup_backoff_max_seconds` = 30); each retry is logged (`start-up not possible yet: {json}`, level WARNING) and announced as a JSON line on stdout (`{"ready": false, "phase": "waiting", "attempt": n, "retry_in_s": s, "error_type": …, "error": …}`); readiness stays `false` |
| Database unreachable at start (connection refused, host not resolvable, timeout, server starting up or shutting down, too many clients) | retried the same way |
| While waiting | nothing is signed, broadcast, journaled or recorded and no heartbeat is written: the network identity and parameter check (§3c) is the first step of every start-up attempt, and the watcher, service and reconciliation loops are built and stepped only after the start-up has passed |
| Optional bound | `[service] startup_timeout_seconds` (or `serve --startup-timeout S`) > 0: after that time the process exits **1** (`StartupTimeout`); 0 (default) waits until stopped. A supervisor restart (below) then starts it again |
| **Never retried — exit non-zero at once (fail closed)** | `NetworkMismatch` (chain id or genesis hash ≠ configuration), `ParamsMismatch` (node parameters ≠ pin), `PinMismatch`, `JournalAhead` and every other journal error, `DatabaseRoleMismatch` (exit 1); configuration errors — missing or unsafe configuration, no dev/test signing configuration, a second instance holding the journal lock (exit **2**); a database that refuses the login (authentication, unknown role or database) and any other error (exit 1) |
| Own node lost **after** start | the loop keeps running: the watcher waits at its cursor, the service tick takes **no decision** (an unanswered node call is never a statement about a transaction), reconciliation records `INCONCLUSIVE` / `CHAIN_UNAVAILABLE`; readiness is `false` (`phase: "own_node_unavailable"`) until the node answers again, then `true` without a restart |
| Node of another network after start | `NetworkMismatch` before the next signature: the process exits 1 and stays down until the configuration is fixed (§11a.6) |
| Database lost after start | the process exits 1; the supervisor restarts it and the start-up retries until the database is back |
| `serve --once` | one start-up attempt, one tick; a node or database that is down exits **1** (no retry) — the M1.2 acceptance step 10b relies on it |
| `SIGTERM` / `SIGINT` | ends the backoff wait or the poll wait at once; the current tick finishes; exit 0; readiness `false` (`phase: "stopped"`) |

**Readiness** is observable two ways: the JSON lines on stdout (`{"tick": n, "ready": true|false, …}` per tick) and,
if `[service] ready_file` is set, a JSON file replaced atomically (temporary file, `fsync`, `rename`) on every
change, retry and tick: `{"ready", "phase" (starting | waiting | running | own_node_unavailable | stopped | failed),
"attempt", "retry_in_s", "error_type", "error", "tick", "pid", "updated_at_ms"}`. The file is not removed: after a
`SIGKILL` it can be stale, so a probe treats the gateway as ready only if `ready` is `true`, `pid` is the running
process and `updated_at_ms` is younger than `max(3 × poll_seconds, 2 × startup_backoff_max_seconds)` plus the longest
reconciliation ingest wait. The gateway has no HTTP endpoint (SEC-GW3); the probe reads the file inside the
container (Compose `healthcheck`) or on the host.

**Supervised restart.** The gateway is always run under a supervisor that restarts it after a non-zero exit, with a
delay, so a lost database or a bounded start-up timeout heals itself while the fail-closed exits stay visible
(alert on restarts, §6):

- **Docker Compose** (OPS-1): `restart: unless-stopped` on the `gateway` service, plus a `healthcheck` that runs a
  small probe of the ready file (`interval: 30s`, `start_period: 60s`); Compose restarts on every exit, so a
  fail-closed exit (`NetworkMismatch`, configuration) restarts into the same refusal — it never signs, and the
  restart loop is the alert (`GatewayRestarting`);
- **systemd** (hosts without containers): `Restart=on-failure`, `RestartSec=10s`, `StartLimitIntervalSec=10min`,
  `StartLimitBurst=10` (after ten failed starts in ten minutes systemd stops trying and the unit is `failed` — the
  alert), `User=yapbet-gw`, `KillSignal=SIGTERM`, `TimeoutStopSec=60s`.

### 3b.2 Mandatory deployment acceptance requirements (deployment only, not exercised by the M1.3 tests)

The M1.2/M1.3 tests run every process as one OS user with a localnet **dev/test wallet** in a temporary directory;
they do not and cannot show the following. Each is a **mandatory acceptance requirement of every deployment** (the
staging rehearsal OPS-D5 and production): a deployment that does not demonstrate all three is not accepted, and the
gateway is not started with real keys on it. Nothing here weakens SEC-GW1, SEC-GW2, SEC-YK1, SEC-YK5 or SEC-K1.

| # | Requirement | How it is shown at acceptance |
|---|---|---|
| DA-1 | **OS-user separation** (SEC-GW1): the gateway runs as its own uid `yapbet-gw`; `api`, `worker`, `migrate`, the node and the backup jobs run as other uids; none of them can read the gateway's configuration, journal or key files; only the operator is in the `docker` group | `id` / `ps -o user` (or `docker inspect … .Config.User`) per service; a read attempt of the gateway's key and journal paths as the application uid fails with permission denied |
| DA-2 | **Key mount** (SEC-GW2, SEC-YK5, §9): the hot and anchor keystores and their passphrase files are mounted **read-only** and **only** into the `gateway` container (files `0400`, owner `yapbet-gw`, directory `0700`); never into `api`, `worker`, `migrate`, the node, backups or images; never environment variables or command-line arguments | `docker inspect` of every container lists the keystore mount only for `gateway`, with `"RW": false`; `stat` of the files; an image scan finds no keystore |
| DA-3 | **Offline cold-key isolation** (SEC-YK1, §11a.3): the cold reserve key is generated and used only on an offline machine that never connects to a network; no online host holds it; online systems know only the cold **address** (watch-only); cold transfers enter only as signed bytes via `yapbet-gateway import-signed` | the operator's written key ceremony record (machine, date, escrow of keystore and passphrase separately, SEC-K5); a search of every online host and backup for the cold keystore finds nothing |

### 3b.3 What the localnet evidence cannot show (F5)

A **failed inclusion** (pinned interface [F5](yapchain-pinned-interface.md): a decided block containing a transaction
with a non-zero result code; it does not consume the nonce and is never final while its window is open) cannot be
produced on an honest localnet: honest YapChain proposers drop failing transactions at PrepareProposal. The gateway
still never assumes it impossible (the watcher records only `executed` transactions; confirmation uses
`executed(sender, nonce)`, not the first inclusion). Its evidence is the **fake chain's byzantine-proposer model**
only (`gateway/tests/watcher/test_watcher_fake.py`, the fake environment of `gateway/tests/conformance/`); the
real-chain tests (`gateway/tests/conformance/` on the localnet, `gateway/tests/reconcile/test_localnet_e2e.py`, the
M1.2 integrated acceptance `gateway/tests/integration/test_m12_e2e.py`) state that they cannot exercise it. This
limitation stays explicit in every acceptance report until YapChain offers a way to produce it (a byzantine
proposer in the localnet tooling) or the read contract S-2 of the pinned interface covers it.

## 3d. Deployment mode (STANDALONE and YAPCHAIN_BACKED)

Normative: [Standalone contract](standalone-contract.md) §1, §4. One application image serves both modes. The mode is a fact in the
database (`deployment_mode_event`), written once by `yapbet-admin init-mode` on a zero ledger and never changed; the
environment only **asserts** it (`YAPBET_DEPLOYMENT_MODE`, required in production for api, worker and admin; a mismatch or a missing
row stops the process).

First start of a new deployment, in order: `yapbet-migrate bootstrap [--mode STANDALONE]` (a STANDALONE deployment gets no gateway login
role), `yapbet-migrate upgrade`, `yapbet-admin init-mode --mode STANDALONE --issuance-cap YIP` (or `--mode YAPCHAIN_BACKED`),
`yapbet-admin bootstrap-ledger`, the first staff account, the grant policy, and in STANDALONE the funding of the grant budget: in production only through the staff console / step-up API
(`staffIssueInternalCurrency`: operator, fresh authentication, `confirm_amount`, audit; no second operator); the admin CLI
`issue-internal-currency --confirm-amount` is dev/test only and refuses `YAPBET_ENVIRONMENT=production`. The welcome grant is
100 YAP (policy default); issuance is never automatic. A BACKED deployment then continues as before (`register-network`,
`register-reserve`, gateway).

A STANDALONE deployment runs `db`, `migrate`, `api`, `worker`, the proxy and monitoring; there is no `gateway`, `yapd` or `cometbft`
process, no chain key and no `ops/yapchain.lock` in the build context, and the process refuses to start with
`YAPBET_FUNDING_ADDRESSES`, `YAPBET_*_FUNDING_MEMO`, `YAPBET_DEPOSIT_CODE_KEY_FILE` or a `YAPBET_GATEWAY_*` variable set. Backup and restore are
the PostgreSQL mechanics of §7 without the gateway journal steps; the database is the sole source of truth of the economy,
so backup retention is its durability guarantee; a restore ends with `yapbet-admin invariant-check --full` (SA-1..SA-4).
The cap and the issued total are visible to operators only (`staffGetEconomy`).

## 3c. Network identity configuration

| Setting | Source | Checked |
|---|---|---|
| `chain_id` | the network's published value (`yapchain-testnet-2` for protocol v2 localnets; the real alpha network's value when it exists) | gateway start and before every signature, against `status` and `/chain` of the node (SEC-GW5); mismatch → refuse, alert, `withdrawals_frozen` |
| `genesis_hash` | the network's published genesis (`yap network query chain` reports it); the node itself is configured with `--genesis-sha256` | as above |
| Protocol and app version | the pinned YapChain release | gateway start; mismatch → refuse signing |
| Address HRP | `tyap` (testnet) | every address parsed by the application and the gateway |
| Reserve, cold and anchor addresses | generated per §11a.3 / SEC-YK1; published in the signed key set and reserve report | the watcher watches exactly these (plus retired addresses, SEC-YK3) |
| Protocol parameters used in previews | `min_fee`, `account_creation_fee`, `max_memo_bytes`, `max_tx_ttl_ms` read from the node (`query params`) and compared with the pin | mismatch → refuse signing and alert (fee previews would be wrong) |

The application shows the network name next to every address and amount on wallet screens. A **testnet reset**
(new genesis) is not a configuration change but an incident: every reserve-backed balance would lose its backing
(§11a.6, OPS-D11).

## 4. Health and readiness

| Endpoint | Served by | Meaning | Checks |
|---|---|---|---|
| `GET /healthz` | api | **liveness** | none beyond the event loop; never touches the database |
| `GET /readyz` | api | **readiness** | (1) database reachable (`SELECT 1` within 1 s); (2) `alembic_version` equals the head built into the image; (3) log-signing key loaded and its key id equals the active public key in the database; (4) the last `invariant_check` run did not fail; (5) `yb_now()` has the production definition and no test-clock table exists ([test strategy §2.1](test-strategy.md#21-test-clock)); (6) required secret files present with safe permissions (SEC-K1). **Chain state is not a readiness condition** (REQ-N12: play continues during a chain stall) |
| worker heartbeat | worker → table `worker_heartbeat` every 30 s | worker alive | heartbeat younger than 2 min (metric) |
| gateway heartbeat and status | gateway → a status row every 30 s | gateway alive; mode (`normal`, `halted`, `reconcile`); node height, latest block time, `catching_up`; last reconciliation result | heartbeat younger than 2 min (metric); shown to members only as "deposits and withdrawals are delayed" |
| gateway readiness | gateway → `[service] ready_file` (JSON, atomic) and the stdout JSON lines (§3b.1) | start-up check passed and the own node answers | `ready` true, `pid` alive, `updated_at_ms` recent; not ready while waiting for the node or database at start or while the own node does not answer; no heartbeat is written before the start-up check has passed |

`/readyz` returns `503` with the names of failed checks (no secrets, no data). Settlement freeze and withdrawal
freeze (§11) are **not** readiness failures; they are reported in the body and as metrics. Both endpoints are
reachable only from the internal network.

## 5. Logging

| Rule | Statement |
|---|---|
| Format | one JSON object per line on stdout: `ts` (UTC, RFC 3339), `level`, `service`, `version` (commit), `request_id` (SEC-AL7), `event`, and event-specific fields |
| Request log | method, route **template**, status, duration, response size, `request_id`, internal `user_id` if authenticated; **no** query strings, bodies, headers or cookies |
| Never logged | email addresses, display names, member-written text, evidence content, login tokens and codes, session tokens, CSRF tokens, idempotency fingerprints' inputs, secrets, raw IPs in application logs; **keystore passphrases, signed transaction bytes (only `tx_id`), deposit codes** (SEC-GW8); withdrawal addresses appear only in gateway logs and only truncated |
| Gateway log | obligation id, intent id, sender (a public YapBet address), nonce, `tx_id`, state transition, CLI exit code; the CLI's stdout/stderr is parsed, never copied raw |
| Node logs | YapChain's own (CometBFT and `yapd`); kept ≤ 14 days with Docker's `local` driver caps; they contain public chain data, no YapBet account data |
| IP addresses | only in Caddy access logs (≤ 14 days, `roll_keep_for 336h`); audit events store `ip_hash` only (SEC-AL3) |
| Retention | application, gateway and proxy logs ≤ 14 days on the host; not included in backups; not shipped off-host |
| Check | a CI log scan (T-OPS) runs the E2E suite with log capture and fails on email-like strings, tokens, IPs, deposit codes or hex blobs the size of a signed transaction outside allowed fields |

## 6. Monitoring and alerting

Metrics: `api`, `worker` and `gateway` expose Prometheus metrics on the internal network (`/metrics`, not proxied).
In addition to the M0.5 metrics (request counts and durations, job runs, due-item lag, outbox state, invariant
results, freeze flags, heartbeats, signed heads, restore-drill result), the gateway exports: node height and latest
block time, `catching_up`, intents by state and age, oldest `UNKNOWN` age, senders in `HALTED`, last reconciliation
result and difference, unmatched reserve transactions, hot / cold / anchor balances, hot cap and floor, grant budget
remaining, suspense total, deposits `SEEN` waiting for DEP-4, last anchor time, network-identity check result. Node
host: YapChain's storage metrics and `yapnode.py status` (progress `stalled`/`idle`, block time vs host clock),
node-exporter disk metrics.

Alerts (email to the operator; critical alerts also to a second address or phone push of the operator's choice).
Initial values are proposals, tuned after M1.11 and the first weeks on the testnet:

| Alert | Condition | Severity |
|---|---|---|
| `InvariantCheckFailed` | last `invariant_check` result = failure (settlement is frozen automatically, REQ-N1) | critical |
| `SettlementOverdue` | any item with `next_due_at < now − 10 min` and not processed, or a `PROPOSED` market past `window_ends_at` by 10 min | critical |
| `SettlementFrozen` | freeze flag on for more than 5 min (reminder every 6 h) | warning |
| `WorkerDown` / `GatewayDown` | worker or gateway heartbeat older than 2 min | critical |
| `ApiNotReady` | `/readyz` failing for 2 min | critical |
| **`GatewayNotReady`** / **`GatewayRestarting`** | gateway readiness (§3b.1) `false` for > 5 min (waiting for its node or database, or the own node not answering), or more than 3 gateway restarts in 30 min (a fail-closed exit such as `NetworkMismatch` restarting into the same refusal) | warning / critical |
| **`ChainStall`** | no new block on the own node for longer than the network heartbeat + 60 s (YapChain's own stall definition, operations guide §17.2; idle with heartbeat blocks is **not** a stall) → warning; **> 15 min** → critical (withdrawals queue, WD-5) | warning / critical |
| **`NodeLagging`** | own node `catching_up = true` for > 5 min, or its height behind the second node by more than a configured number of blocks for > 5 min, or block time ahead of the host clock by > 30 s | warning |
| **`IntentUnknownTooLong`** | an intent in `UNKNOWN` for > 30 min while the chain produces blocks, or still `UNKNOWN` 15 min after its `expires_at` (a non-execution proof should be possible by then) | warning → critical |
| **`GatewayHalted`** | any sender in `HALTED` (foreign nonce use, SEC-GW6) | critical (page) |
| **`ReconciliationFailed`** | reserve identity failed or an unmatched reserve transaction exists (SEC-GW7) — withdrawals and settlement are frozen automatically | critical (page) |
| **`NetworkIdentityMismatch`** | node chain id, genesis hash, protocol version or parameters differ from configuration | critical |
| **`HotReserveLow`** | hot balance below the configured floor, or below the sum of approved and queued withdrawals | warning (top-up, §11a.3) |
| **`HotReserveAboveCap`** | hot balance above the cap for > 1 h (the hot → cold sweep did not happen) | warning |
| **`GrantBudgetLow`** | grant budget below a configured fraction (proposal: 10 %) or below a configured number of grants; `GrantBudgetExhausted` when grants are refused for budget | warning |
| **`AnchorOverdue`** | no final anchor for > 26 h while the chain is live | warning |
| **`SuspenseGrowing`** | suspense deposits older than 7 days, or more than 3 new suspense deposits in 24 h | warning |
| **`NodeDisk`** | YapChain storage thresholds (LMDB map use, disk use per operations guide §16.2), node filesystem > 80 % / > 90 % | warning / critical |
| `BackupStale` | last successful WAL archive push older than 10 min, or last successful full backup older than 26 h, or last off-site copy older than 26 h | critical |
| `EvidenceBackupStale` | last successful restic backup older than 26 h | warning |
| `RestoreDrillStale` | last successful restore drill older than 35 days | warning |
| `DiskSpace` | any filesystem > 80 % (warning), > 90 % (critical), or predicted full within 7 days | warning / critical |
| `CertExpiry` | certificate expires within 14 days | warning |
| `ErrorRate` | 5xx > 2 % of requests over 10 min with ≥ 50 requests, or any 5xx on settlement or withdrawal paths | warning |
| `EmailDeliveryFailures` | outbox messages failed permanently > 3 in 1 h, or provider errors for 15 min, or oldest pending message > 15 min | warning (critical for login emails) |
| `ClockStep` | chrony reports a step or `|offset| > 1 s` (TIME-5) | warning |
| `SignedHeadMissing` | a community with activity has no signed head for > 26 h | warning |
| `ExternalHeartbeatMissed` | raised by the external dead-man's switch when Alertmanager's watchdog stops | critical |

Runbook entries for every alert live in `ops/runbooks/` (created in M1.11) and are linked from the alert annotation;
the chain runbooks are summarised in §11a.

## 7. Backups and restore

### 7.1 Backups

| Item | Method | Schedule | Retention |
|---|---|---|---|
| PostgreSQL (including obligations, intents with signed bytes, deposits, watcher cursor) | pgBackRest: continuous WAL archive; **daily full backup** | WAL continuous; full 03:00 UTC | **35 days** in both repositories (SEC-B3) |
| Repositories | `repo1`: local volume on a separate disk if available; `repo2`: off-site S3-compatible object storage at another provider/region, **client-side encrypted**, write-only credentials and object lock where available (SEC-B1/B2) | — | — |
| Evidence files | restic, encrypted, to the off-site storage | daily | 35 days |
| Deletion journal | exported with each backup and separately (SEC-B4) | daily | 35 days |
| Configuration | in git without secrets; `ops/yapchain.lock` and the network identity (§3c) included | — | — |
| Secrets and keys | escrow per SEC-K5 — including the hot, anchor and cold keystores with passphrases stored separately; **never** in backups | on change | until superseded |
| YapChain node data | not backed up (§3a) | — | — |

Verification after every backup: `pgbackrest check` and `pgbackrest verify` (weekly for the full repository);
`restic check` weekly with `--read-data-subset=10%`.

### 7.2 Restore verification (scheduled drill)

| When | What |
|---|---|
| **Weekly**, automated on the host | restore the latest backup from `repo1` with PITR to "now − 5 min" into a scratch PostgreSQL container on an isolated network (no gateway, no node access, no keys); run `verify-restore`: (1) migrations at head; (2) full `invariant_check`; (3) community-log hash chains and signatures; (4) audit-log chain up to the restored point and comparison with the last emailed signed audit head; (5) last signed community heads match the restored rows; (6) row counts plausible; (7) restored intents and watcher cursor internally consistent (every `SIGNED`/`BROADCAST` intent has bytes and `tx_id`); write the result metric; destroy the scratch instance |
| **Monthly**, automated | the same from **`repo2` (off-site)** |
| **Before the alpha** and after any backup configuration change, manual | full drill on a **separate VPS** using only the escrowed backup key and off-site credentials (T-BAK-05): restore, start the full stack in maintenance mode with the gateway in **reconcile mode** against a node of the same network, run the chain reconciliation of §11a.5, record RTO |

### 7.3 Real restore (incident)

1. Freeze settlement, set `withdrawals_frozen`, stop the gateway, enable maintenance mode (§11).
2. Choose the restore point (PITR target time or the last consistent point before corruption).
3. Restore into a new data volume; keep the damaged volume for analysis.
4. Re-apply the deletion journal entries after the restore point (SEC-B4).
5. Verify as in §7.2.
6. **Reconcile with the chain before anything is signed** (§11a.5): the gateway starts in reconcile mode; the watcher
   re-derives deposits after the restored cursor (credits are keyed by `tx_id`, so nothing is credited twice);
   reserve transactions after the restore point are matched to obligations; intents lost by the restore are detected
   because the chain's `nonce(sender)` exceeds the highest restored nonce; withdrawals resume only when no
   transaction is unmatched and the reserve identity holds (REQ-N10).
7. Append an incident entry to every community log stating the restore point and that entries after a given index
   were lost (entry type in [canonical formats](canonical-formats.md); see §13), and re-issue signed heads.
8. **Receipts issued after the restore point** are honoured: members submit them through the receipt-recovery form;
   the operator compensates affected members by **corrections credited from operator equity** (REQ-R8, never a
   debit, never newly created YAP) with a public correction entry.
9. Reopen; publish a post-incident note to affected communities.

## 8. Upgrades and rollback

### 8.1 Upgrade procedure (application and gateway)

| Step | Action |
|---|---|
| 1 | CI builds images on `main` (all jobs green, including the localnet job), tagged with the commit; the host pulls by digest |
| 2 | Announce the window 24 h ahead if downtime is expected (alpha: windows of ≤ 30 min are acceptable) |
| 3 | `pgbackrest backup --type=full` (or confirm one from the last hour) and record the WAL position |
| 4 | Maintenance mode on; stop the worker; stop the gateway (intents are persisted; stopping it between steps loses nothing) |
| 5 | Run `migrate` (owner role), **expand/contract** only |
| 6 | Start new `api`, `worker` and `gateway`; wait for `/readyz` and a gateway heartbeat in `normal` mode; run the smoke script (login as a test account, read a market, place and verify a prediction in a test community; gateway status shows the node height advancing) |
| 7 | Maintenance mode off; watch error rate, settlement and intent metrics for 30 min |

### 8.2 YapChain node upgrades and pin changes

The node follows YapChain's upgrade procedure (operations guide §14) and the network operator's announcements. A pin
change in YapBet (`ops/yapchain.lock`) is a normal release: CI re-runs `T-CHAIN-CONF` and the gateway suite on the new
pin ([test strategy §2.4](test-strategy.md#24-chain-test-environments)); the gateway image is rebuilt with the new
`yap` binary; the node is upgraded first, then the gateway. A protocol change that alters fees, expiry, memo limits or
query paths is a stop condition for the release, not a configuration change.

### 8.3 Rollback

| Situation | Action | Consequences |
|---|---|---|
| New code misbehaves, schema change was expand-only | redeploy the previous image digest | none for data |
| Migration failed midway | re-runnable migrations; fix forward | maintenance window extends |
| Data damaged by a bug (wrong postings, wrong settlement) | **fix forward**: freeze settlement, correct with corrections from operator equity and public correction entries (REQ-R8) | visible, logged corrections; no history rewrite |
| Gateway bug after signing started | stop the gateway; never "roll back" an intent — signed bytes may still execute; the previous gateway version resumes from the persisted state | intents complete exactly once |
| Unrecoverable corruption | **database restore as the last resort** (§7.3) including chain reconciliation | loses accepted actions after the restore point; members' receipts expose the regression; compensation by corrections; must be announced |

Down-migrations are never run in production.

## 9. Secrets on the host

Follows [auth and security §9](auth-and-security.md#9-secrets-keys-and-backups) (SEC-K1…K6, SEC-YK1…YK5). With
Compose: secrets are files in `/etc/yapbet/secrets/<service>/` (directory `0700`, files `0400`, owned by the uid the
consuming container runs as), mounted as Compose `secrets:` at `/run/secrets/…`; they are never environment
variables, command-line arguments or build arguments. Every service refuses to start if a file is missing, empty or
readable by others (T-SEC-28).

| Secret | Mounted into | Never mounted into |
|---|---|---|
| hot reserve keystore + passphrase, anchor keystore + passphrase | `gateway` | `api`, `worker`, node, backups |
| `yapbet_gateway` DB credential | `gateway` | `api`, `worker` |
| log-signing key, `k_member`, `k_session`, `k_deposit`, app DB credential, email credential | `api` / `worker` as needed | `gateway`, node |
| cold reserve key | **nowhere online** (§11a.3) | every host |
| backup encryption key | `pgbackrest`, `restic` | everything else |

## 10. Email delivery (owner decision, legal review)

| Option | Pros | Cons |
|---|---|---|
| **Transactional provider (recommended)**, EU data region, signed data-processing agreement, open/click tracking **disabled** | good deliverability for login links; bounce and complaint feedback | a processor receives recipient addresses and email content; provider choice needs legal review (REQ-N8) |
| Own SMTP (Postfix on the VPS) | no third-party processor | poor deliverability from new IPs, port 25 often blocked |

Rules for either: SPF, DKIM and DMARC (`p=quarantine` at least); emails contain no market content beyond titles where
the privacy rules allow, never names-hidden participation, never full addresses or deposit codes; click tracking
stays off because it rewrites login links; delivery failures are recorded in the outbox and alerted (§6).

## 11. Incident procedure

| Switch | Effect | How |
|---|---|---|
| **Settlement freeze** | no settlement transaction commits; closing, proposing, disputing and predicting continue | automatically by a failed `invariant_check` or reconciliation (REQ-N1, REQ-W6); manually by `yapbet-admin settlement freeze --reason …`; audit-logged; banner |
| **Withdrawal freeze** (`withdrawals_frozen`) | no withdrawal is approved or signed; requests return `WITHDRAWALS_PAUSED`; deposits are still observed and credited; play continues | automatically by reconciliation failure, network-identity mismatch or `HALTED` (SEC-W9); manually `yapbet-admin withdrawals freeze --reason …`; lifting requires a passing reconciliation that started after the freeze (SEC-W10) |

**Lifting a freeze.** The gateway and moderators may raise a freeze; only an operator lifts it, and only after a
reconciliation run that started after the freeze has passed (not `INCONCLUSIVE`); the lift is an audit event and an
`OPERATOR_NOTICE`. **Gateway intent journal.** The gateway appends every planned nonce and every signed transaction
(bytes, `tx_id`, nonce, expiry) to an append-only journal on its own volume **before** broadcast; the journal is
backed up separately. After a database restore, every journal entry after the restore point is re-imported and
confirmed against the chain before any new signing (restore runbook).
| **Gateway halt / reconcile mode** | no signing at all; watcher and reconciliation continue | automatically on `HALTED`; manually `yapbet-admin gateway mode reconcile` |
| **Maintenance mode** | all state-changing requests return `MAINTENANCE`; reads continue | `yapbet-admin maintenance on --reason …` |
| Lift | after the cause is fixed and the checks pass | audit-logged |

Steps: (1) detect; (2) freeze or maintenance; (3) preserve evidence (logs within the 14-day window, a fresh backup,
the damaged volume, an export of the gateway's intents); (4) diagnose against invariants, log chains and the chain;
(5) fix forward (corrections) or restore (§7.3); (6) notify affected communities within 72 h; (7) for personal-data
breaches, the legal notification duties apply (**legal**); (8) post-incident note in `ops/incidents/` and a
regression test (T-SECREG).

## 11a. Chain runbooks (summaries; full text in `ops/runbooks/`, M1.11)

### 11a.1 Chain stall or quorum loss

| Step | Action |
|---|---|
| 1 | Confirm on the own node and on the second node or the network operator's status: is the **network** stalled, or only the own node (then §11a.7)? |
| 2 | Nothing inside YapBet "fixes" the chain: play and settlement continue (REQ-N12); deposits show "on its way", withdrawals "sent, waiting for the network"; after 15 min new withdrawals queue (WD-5); anchors queue |
| 3 | Post the in-app status banner; inform the YapChain network operator if they are not aware |
| 4 | **Never** treat a stalled `UNKNOWN` intent as failed and never re-sign: without a final block after `expires_at` there is no non-execution proof |
| 5 | When blocks resume: watch intents reach `FINAL` or receive the proof; reconciliation must pass before the banner is removed |

### 11a.2 Foreign nonce halt (`HALTED`)

| Step | Action |
|---|---|
| 1 | Treat as **key compromise until proven otherwise** (T13/TY1). Signing by that sender is already stopped and withdrawals are frozen (SEC-GW6) |
| 2 | Identify the foreign transaction (`executed(sender, nonce)` on the own node): recipient, amount, time |
| 3 | If the key is compromised or the cause is unknown: §11a.4 (move the remaining funds, public notice) |
| 4 | If it was out-of-band signing by the operator (a procedural error): record it as an obligation with staff evidence, reconcile, and rotate anyway if the procedure cannot exclude a copy of the key |
| 5 | Unfreeze only after a passing reconciliation started after the halt (SEC-W10); the affected intents are resolved manually and audit-logged |

### 11a.3 Reserve top-up cold → hot (and cold key handling)

| Step | Action |
|---|---|
| 0 | **Cold key lifecycle** (SEC-YK1): generated with the YapChain CLI on an offline machine that never connects to a network; keystore and passphrase escrowed separately (SEC-K5); only the address is configured online (watch-only) |
| 1 | `HotReserveLow` fires or queued withdrawals exceed the hot balance; the staff console creates a `topup` obligation with the amount, the cold nonce (from the own node's `query account`) and a suggested expiry (latest block time + at most `max_tx_ttl_ms`: the admission window is 1 h, so the transfer must be broadcast within it) |
| 2 | On the offline machine: `yap tx transfer --from cold --to <hot> --amount … --nonce … --fee … --expires … --chain-id … --out topup.hex` |
| 3 | Carry the signed hex (USB or QR) to the gateway host and import it: the gateway checks sender, recipient, amount, nonce, chain id and expiry against the obligation, persists the bytes and tracks the intent like its own (broadcast, `UNKNOWN`, `FINAL`, non-execution proof) |
| 4 | If the window passes without execution and the proof exists: sign again offline **with the same nonce** |
| 5 | Any cold-address transaction that was not imported raises the unmatched-transaction alert (SEC-GW7) and is handled as §11a.2 |
| Reverse | the hot → cold sweep above the cap is an ordinary gateway obligation (SEC-YK2) |

### 11a.4 Key compromise

| Step | Action |
|---|---|
| 1 | Freeze withdrawals; stop signing from the affected address |
| 2 | Create a new key and address (SEC-YK1); **move the remaining funds from the old to the new address** with an obligation (exactly-once rules) — the attacker can spend up to the hot cap meanwhile (T14) |
| 3 | **Public notice**: publish the new address in the signed key set and reserve report, an in-app notice and a community-log incident entry **before** deposit instructions change; tell members not to deposit to the old address |
| 4 | Keep watching the old address indefinitely; late deposits are credited and swept (SEC-YK3) |
| 5 | Reconcile; account for any loss as described in the [accounting invariants](accounting-invariants.md) (members' balances are then not fully backed, T15 — disclosed in the reserve report); unfreeze after a passing reconciliation |
| 6 | Root-cause analysis of the gateway host; rebuild it from images |

### 11a.5 Database restore → reconcile with the chain before resuming withdrawals

| Step | Action |
|---|---|
| 1 | After §7.3 steps 1–5 the gateway starts in reconcile mode; `withdrawals_frozen` stays set |
| 2 | The watcher re-scans final blocks from the restored cursor; deposits after the restore point are credited once (`UNIQUE(tx_id)`) |
| 3 | For each reserve and anchor address: compare the chain's `nonce(sender)` with the highest restored nonce; for every gap, find the executed transaction (`executed(sender, nonce)`) and match it to a restored obligation |
| 4 | **Unmatched executed transactions** (for example a withdrawal requested, signed and executed after the backup point, whose request row was lost) are never resolved automatically: staff reconstructs the obligation from evidence (gateway logs within 14 days, member receipts, the transaction itself), records it with an audit event and posts it; the incident note documents every member balance affected |
| 5 | Reserve identity must hold with zero unmatched transactions; then unfreeze (SEC-W10) and resume signing |

**Signed attempts newer than the restored database** (M1.2; T-CRASH-16, accounting §9.6): the gateway's journal is
authoritative for what was signed. With the gateway and the worker stopped, after the restore:

| Step | Command (role) | Effect |
|---|---|---|
| R1 | `yapbet-gateway restore-export --config gateway.toml --out export.json` (gateway role, read-only) | verifies the journal (hash chain, identifiers recomputed from the bytes) and writes the application records — obligation terms, and for a withdrawal the withdrawal record — of every journaled attempt whose obligation the database lacks |
| R2 | `yapbet-admin restore-obligations --input export.json` (application role) | re-creates, through the application's own code and guards, the withdrawal (`REQUESTED` + its `WITHDRAWAL_REQUEST` posting), its staff review and approval, and the obligation with its journaled id; a fee waiver, a balance that no longer covers the request or a reviewer without a staff grant stops it for an owner decision |
| R3 | `yapbet-gateway reimport-journal --config gateway.toml` (owner role, `[restore]`) | re-imports the intents and attempts as **potentially executable** (`UNKNOWN`), proven ones `NOT_EXECUTED`, executed ones `FINAL`; `next_nonce` raised past them; it never writes an application table |
| R4 | start the worker and the gateway | the watcher re-scans from the restored cursor and finalises what executed; the worker moves `APPROVED` → `SENT` → `FINAL`; nothing is signed twice (the gateway refuses to start while the journal is ahead of the database) |

Demonstrated on the real localnet by the M1.2 integrated acceptance (`gateway/tests/integration/test_m12_e2e.py`).

### 11a.6 Network identity change or testnet reset

| Step | Action |
|---|---|
| 1 | The gateway refuses to sign (`NetworkIdentityMismatch`); withdrawals freeze |
| 2 | Determine with the network operator whether the node was misconfigured (fix the node) or the network was reset (new genesis) |
| 3 | A reset is an **owner-level incident**: the YAP backing members' balances no longer exists on the new network. Nothing is signed on a new network until the owner decides how balances are treated (OPS-D11) and the configuration (§3c) is changed by a reviewed commit |

### 11a.7 Own node behind, unhealthy or out of disk

Follow YapChain's operations guide (§13 diagnostics, §16.4 MAP_FULL, §16.5 disk full). While the own node is behind,
the gateway does not sign (it cannot compute an expiry from a stale block time) and the watcher waits; nothing is
credited from another source. Rebuilding the node from genesis is safe (it holds no YapBet state); its duration on the
real network is measured in M1.11.

### 11a.7a Gateway HALT after a verification mismatch

A signed file whose decoded fields differ from the obligation (R-3, R-5) is destroyed and **halts signing for that
sender** (journal line `halt`; the restarted gateway keeps the halt). Nothing was stored, journaled or sent.

| Step | Action |
|---|---|
| 1 | Treat it as a signer or verifier defect (wrong CLI image, wallet, key name or a decoder regression); compare the pinned image digests (`yapbet-gateway check`) and the alert's mismatching fields |
| 2 | Fix the cause (pin, image, wallet configuration); never edit the journal |
| 3 | Stop the gateway (`clear-halt` takes the same single-instance lock as `serve`) |
| 4 | `yapbet-gateway clear-halt --config gateway.toml --sender <address> --operator <name> --reason "<at least 20 characters>"`: refused unless a fresh **verification probe** passes (a throwaway transfer signed offline with an expiry before the latest block — it can never execute — decoded and compared; deleted at once, never stored, journaled or sent); on success it appends an `unhalt` journal line (hash-chained, fsynced: the audit record with operator, reason and the cleared halt) |
| 5 | Start the gateway; the obligations signed after the halt proceed as usual |

A `HALTED` intent (a foreign transaction on our nonce, §11a.2) is **not** cleared by this command: it is a reserve
incident for reconciliation and an owner decision.

### 11a.8 Grant budget exhausted

Grants are refused with `REFUSED` and the member sees the reason (REQ-W5); the operator decides whether to fund the
budget again by an on-chain transfer from the faucet allocation to the reserve (a YapChain team action while no
faucet service exists, [ecosystem dependencies](../plans/ecosystem-dependencies.md) E11). The grant budget never
goes below zero.

### 11a.9 One-off: grant e-mail exclusion backfill (before the alpha; owner decision 6 of the M1.6 acceptance)

`yapbet-admin backfill-grant-email-exclusions --operator UUID [--dry-run]` (code:
`backend/src/yapbet/identity/grant_email_backfill.py`; tests: `backend/tests/test_m16_grant_email_backfill.py`).

**Analysis — how the identifiers were written.**

| Version | What wrote `grant_email_exclusion` | Effect |
|---|---|---|
| M1.5 (revision 0008) | only an address change (self-service or operator reassignment): the **old** address's hash, for any account with a `welcome_grant` row — credited **or refused** (`identity.address`, `INSERT … ON CONFLICT DO NOTHING`) | the credit itself wrote nothing; temporary refusals were over-excluded |
| M1.6 (revision 0009, D75) | the credit records every identifier the account holds (PROVISIONAL ones and the current address) as GRANTED in the crediting transaction; an address change records the old hash as GRANTED if the account is credited, else as PROVISIONAL (`grant_email_provisional`) | first successful issuance wins; a temporary refusal excludes nobody |

Revision 0009 converted nothing: rows written under M1.5 are read as GRANTED. Addresses are stored only in
`app_user.email` (normalised, plaintext, PD, erased at deletion); the identifiers are `HMAC-SHA-256(k_member,
"yapbet/v1/grant-email" ‖ lower(address))`, so they can be computed only in the application with `k_member`, and only
for an address that is still stored. `app_user_email_uq` is on `lower(email)` for every non-NULL address, the same
equivalence as the identifier.

**The exact gap.** An account credited before M1.6 that still holds the address it was credited with has no GRANTED
row for it. That address already cannot fund a second grant while the account holds it (the unique index), and it
becomes GRANTED when the account changes it (the M1.6 change path); no code path releases an address otherwise yet.
The gap is therefore latent: it opens when an address is released without the change path (the M1.9 erasure sets
`email = NULL`), and it means the database backstop D75 relies on (the primary key of `grant_email_exclusion`) is
missing for these identifiers — e.g. an account that used the same address before (a PROVISIONAL identifier) could be
credited with it although the earlier account's credit came first. Not part of the gap: an address acquired **after**
the credit (it was no identifier at the credit, exactly as for an account credited under M1.6; it becomes GRANTED when
left), and the old addresses of credited accounts (M1.5 and M1.6 both recorded them at the change).

**What cannot be established, and is reported instead.** Addresses a pre-M1.6 account used *before* its credit
without a `welcome_grant` row at that time were never recorded and no raw address is retained: they cannot be
recovered (a limitation, not guessed). M1.5's over-exclusions (rows owned by accounts that were never credited)
cannot be told apart from a real exclusion without the owner's decision and the table is append-only: they are listed
(`legacy_uncredited`) for manual review, never deleted or converted by the command.

**What the command does.** One transaction: it reads every account with a `CREDITED` grant, takes the `GRANT_EMAIL`
advisory locks of their current-address hashes in ascending order (the D75 lock order of claims and address
changes), re-reads under the locks and, per account:

| Case | Result |
|---|---|
| the latest address change (`security_hold_until` − 24 h; every change path sets it, nothing clears it) and the `ACCOUNT_EMAIL_CHANGED` audit events are earlier than `credited_at` and the hash is unowned | GRANTED row inserted (`inserted`) |
| the hash is already GRANTED to the account | `already_present` |
| the address changed after the credit | `changed_after_credit` (nothing to do) |
| the hash is GRANTED to another account | `conflicts` (never overwritten; review) |
| a change at the credit's instant, or an audit event after the credit that the hold does not show | `ambiguous` (review) |
| no address (erased) | `unrecoverable` |
| the address changed between the first read and the locks | `changed_during_run` (rerun) |

It writes no grant, posting, balance, receipt, provisional row or raw address; it prints account ids and counts,
never an address or a hash; a run (not a dry run) appends one audit event `GRANT_EMAIL_EXCLUSIONS_BACKFILLED` (actor
the operator, counts only). A failure rolls the whole run back; a rerun is idempotent.

**Pre-alpha execution procedure** (the operator, on the alpha host; **an agent never runs it against an external or
production database** — only against local test databases):

1. *Preconditions*: revision 0009 applied (`yapbet-migrate check`), the API and the worker running the M1.6 build,
   `YAPBET_MEMBER_ID_KEY_FILE` is the deployment's `k_member` (a wrong key would write useless identifiers; it shows in
   the dry run as `already_present = 0` although accounts were credited under M1.6), an active OPERATOR account id.
2. *Backup*: a fresh `pg_dump` per §7.1, verified restorable (§7.2) before the run.
3. *Dry run*: `yapbet-admin backfill-grant-email-exclusions --operator <id> --dry-run`; keep the JSON output with the
   change record. It takes the locks briefly and writes nothing.
4. *Review*: every `conflicts`, `ambiguous`, `unrecoverable` and `legacy_uncredited` entry is reviewed by the owner
   before the run (account ids only; look up the grant and audit history in the database). Nothing in these lists
   is changed by the command; a decision to delete or convert a legacy row is an owner decision with its own
   migration. If `changed_during_run` is non-zero, repeat the dry run.
5. *Execution*: the same command without `--dry-run`, in a quiet period (claims and address changes that share an
   identifier wait for it, briefly). Exit code 0 and the JSON output are kept with the change record.
6. *Verification*: a second run reports `inserted = 0` and the same `already_present` + previous `inserted`; the
   invariant check (`yapbet-admin invariant-check`) passes; the ledger totals, grant counts and the grant budget are
   unchanged (compare `staffGetGrantBudget` and `yapbet-admin invariant-check` before and after); the audit event is
   present.
7. *Rollback*: none needed for a failed run (one transaction). A completed run is not reversible through the
   application (the table is append-only); if it must be undone, restore the backup of step 2.

## 12. Capacity and resources: measured in M1.11, not assumed

No capacity, latency or availability guarantee is made. M1.11 measures, on the production-like VPS class and on the
real testnet where the measurement needs it, and records in its report:

| Measurement | Method |
|---|---|
| Latency (p50/p95/p99) of `placePrediction`, `getMarket`, `acceptChallenge`, settlement of a 30-predictor market, board reads | scripted load with fictional communities: 10 communities × 30 members, 1 request per 10 s per active member, plus bursts near `close_at` |
| Per-community serialisation (log head lock) | throughput and wait time of accepted actions in one community under concurrent load |
| Resource use of the application | CPU and RSS of each container at idle and under the load above; PostgreSQL cache hit ratio |
| **Resource use of the node** | CPU, RSS **and page-cache footprint** of `yapd` and CometBFT on the real testnet, at idle and while the gateway works; disk growth per day; resync time from genesis |
| **Do node and application fit on one VPS?** | the two measurements above together on the budget VPS class (≈ 2–4 GB RAM) — **to be measured**; if they do not fit with headroom, §2.1 option B (a second small VPS for the node) |
| **Chain-facing timings** (observed, not promised) | deposit in a final block → `CREDITED`; withdrawal `APPROVED` → `FINAL`; anchor obligation → `FINAL`; they depend on the network's block production and are reported as observed |
| Storage growth | bytes per prediction, per market, per log entry, per intent and deposit row vs the M0.3 estimate (≈ 2.5 KB per prediction) |
| WAL volume per day and backup size / duration | from pgBackRest |
| Restore time (RTO), data-loss window (RPO) and **chain reconciliation time after a restore** | from the drills of §7.2 |
| Worker and gateway lag | due-item lag under load; intent age by state |
| Email | time from outbox insert to provider acceptance |

The owner then sets the alpha limits (number of communities and members, hot cap, withdrawal limits) from these
numbers.

## 13. Owner decisions and open points

| # | Decision | Recommended default |
|---|---|---|
| OPS-D1 | Hosting provider and region (REQ-N8, legal) | EU provider and region after legal review |
| OPS-D2 | Email: provider vs own SMTP (§10) | transactional provider, EU region, tracking off |
| OPS-D3 | Off-site backup provider | S3-compatible storage at a different provider than the VPS, object lock on |
| OPS-D4 | Critical-alert channel | email + one push channel the operator already uses |
| OPS-D5 | Staging | a second small VPS for upgrade rehearsals, the pre-alpha restore drill and gateway rehearsals on the testnet with its **own** reserve addresses; destroyed between uses |
| OPS-D6 | Restore incident log entry | ask the canonical-formats owner to add an incident entry type (§7.3 step 7) |
| OPS-D7 | Node placement (§2.1) | decide after the M1.11 measurement: one VPS if it fits with headroom, otherwise a second small VPS for the node over WireGuard |
| OPS-D8 | Second independent node for DEP-4 | a node operated by someone other than YapBet (for example the network operator's public full node over TLS) — independence of operator matters more than of host; until available, large deposits stay uncredited; staff confirmation is not second-node verification (any temporary alternative needs explicit owner approval) |
| OPS-D9 | Hot cap, hot floor, review threshold | start small (a few times the SEC-W6 per-user daily limit) and adjust from observed withdrawals; there is no data before the alpha |
| OPS-D10 | Grant budget alert thresholds | 10 % of the budget or 20 grants remaining |
| OPS-D11 | Testnet reset policy | agree with the YapChain network operator **before** the alpha that the alpha network is not reset while YapBet holds reserves, or that resets are announced with a migration window; YapBet's response to an unannounced reset needs an owner decision |
| OPS-D12 | Who may sign cold transfers | the operator alone in the alpha, every signature audit-logged; a second person when staff exists |
