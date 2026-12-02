#!/usr/bin/env python3
"""YapChain localnet for the YapBet chain gateway (M1.1, test layer C2).

Standard library only; run with ``python3 -I``. Everything comes from the pinned PUBLIC YapChain source recorded in
``ops/yapchain.lock``: the source is cloned by commit SHA and verified, the images are built with YapChain's own
``docker/Dockerfile`` under YapBet's own tags (never ``yapchain:local``), and the network is created with YapChain's
own ``scripts/ops/yapnode.py localnet`` and started with its ``deploy/compose`` files.

Commands::

    fetch    --src DIR                      clone the pinned commit (by SHA) and verify it
    build    --src DIR [--out FILE]         docker build both targets with the lock's YapBet tags; record ids
    create   --dir DIR --src DIR [...]      4 validators + 1 full node (yapnode.py localnet), YapBet config
    start    --dir DIR [--timeout S]        docker compose up -d, then wait until ready
    wait     --dir DIR [--timeout S]        readiness: every node has blocks, the full node caught up, /chain ok
    status   --dir DIR                      heights, times and catching_up of every node (JSON)
    node     --dir DIR --stop|--start|--pause|--unpause NODE...   control single nodes (fault tests)
    gateway-config --dir DIR                write DIR/yapbet-gateway.toml for `yapbet-gateway check`
    stop     --dir DIR                      docker compose stop
    destroy  --dir DIR                      docker compose down (containers, network) and delete DIR

The localnet's wallet holds dev-only keys created by yapnode.py with a random password; ``create`` marks it with
``yapbet-test-wallet.json`` so the gateway's dev signing accepts it (and nothing else) in M1.1.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
LOCK = os.path.join(REPO, "ops", "yapchain.lock")
CONFIG_NAME = "yapbet-localnet.json"
MARKER_NAME = "yapbet-test-wallet.json"
DOCKER = os.environ.get("YAPBET_DOCKER", "docker")


class LocalnetError(Exception):
    pass


def log(msg: str) -> None:
    print(f"[localnet] {msg}", file=sys.stderr, flush=True)


def run(cmd, check=True, capture=True, env=None, cwd=None):
    r = subprocess.run(cmd, capture_output=capture, text=True, env=env, cwd=cwd, check=False)
    if check and r.returncode != 0:
        raise LocalnetError(f"{' '.join(cmd)} failed ({r.returncode}): {(r.stderr or '').strip()[-2000:]}")
    return r


def load_lock(path=LOCK):
    with open(path, encoding="utf-8") as f:
        lock = json.load(f)
    if not re.fullmatch(r"[0-9a-f]{40}", lock["commit"]):
        raise LocalnetError("lock: commit must be a full 40-hex SHA")
    for t in lock["build"]["targets"].values():
        if t["image"] in lock["build"]["forbidden_tags"]:
            raise LocalnetError(f"lock: image tag {t['image']} is reserved for YapChain's own builds")
    return lock


def git_head(src):
    return run(["git", "-C", src, "rev-parse", "HEAD"]).stdout.strip()


def verify_source(src, lock):
    head = git_head(src)
    if head != lock["commit"]:
        raise LocalnetError(f"{src} is at {head}, the pin is {lock['commit']}")
    dirty = run(["git", "-C", src, "status", "--porcelain", "--untracked-files=no"]).stdout.strip()
    if dirty:
        raise LocalnetError(f"{src} has local modifications; refusing to use it:\n{dirty}")
    return head


# ------------------------------------------------------------------ fetch / build


def cmd_fetch(src, lock):
    if os.path.exists(os.path.join(src, ".git")):
        log(f"{src} exists; verifying")
        return verify_source(src, lock)
    os.makedirs(src, exist_ok=True)
    run(["git", "-C", src, "init", "-q"])
    run(["git", "-C", src, "remote", "add", "origin", lock["repository"]])
    t0 = time.monotonic()
    run(["git", "-C", src, "fetch", "-q", "--depth", "1", "origin", lock["commit"]])
    run(["git", "-C", src, "checkout", "-q", "--detach", "FETCH_HEAD"])
    head = verify_source(src, lock)
    log(f"fetched {lock['repository']} @ {head} in {time.monotonic() - t0:.1f}s")
    return head


def image_info(tag):
    r = run([DOCKER, "image", "inspect", tag], check=False)
    if r.returncode != 0:
        return None
    return json.loads(r.stdout)[0]


def binary_sha256(image, paths):
    r = run([DOCKER, "run", "--rm", "--network", "none", "--entrypoint", "sha256sum", image, *paths])
    out = {}
    for line in r.stdout.splitlines():
        digest, path = line.split()
        out[path] = digest
    return out


def cmd_build(src, lock, out=None, no_cache=False):
    verify_source(src, lock)
    b = lock["build"]
    report = {"commit": lock["commit"], "images": {}}
    for name, t in b["targets"].items():
        tag = t["image"]
        if tag in b["forbidden_tags"]:
            raise LocalnetError(f"refusing to tag {tag}")
        cmd = [
            DOCKER,
            "build",
            "-f",
            os.path.join(src, b["dockerfile"]),
            "--target",
            t["target"],
            "-t",
            tag,
            "--provenance=false",
        ]  # provenance attestations carry timestamps: ids would differ per build
        if no_cache:
            cmd.append("--no-cache")
        cmd.append(os.path.join(src, b["context"]))
        log(f"building {tag} (target {t['target']}) ...")
        t0 = time.monotonic()
        r = subprocess.run(cmd, check=False)
        if r.returncode != 0:
            raise LocalnetError(f"docker build of {t['target']} failed ({r.returncode})")
        took = time.monotonic() - t0
        info = image_info(tag)
        entry = {
            "tag": tag,
            "id": info["Id"],
            "build_seconds": round(took, 1),
            "size_bytes": info["Size"],
            "expected_id": t.get("image_id"),
            "id_matches_lock": info["Id"] == t.get("image_id"),
        }
        if "binaries_sha256" in t:
            got = binary_sha256(tag, list(t["binaries_sha256"]))
            entry["binaries_sha256"] = got
            entry["binaries_match_lock"] = got == t["binaries_sha256"]
        report["images"][name] = entry
        log(f"{tag}: {info['Id']} in {took:.1f}s (id matches lock: {entry['id_matches_lock']})")
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
    return report


def check_images(lock):
    """The images the localnet uses must be the lock's images: same binaries (ids recorded for information)."""
    result = {}
    for name, t in lock["build"]["targets"].items():
        info = image_info(t["image"])
        if info is None:
            raise LocalnetError(f"image {t['image']} missing: run `build` first")
        result[name] = {"image": t["image"], "id": info["Id"], "id_matches_lock": info["Id"] == t.get("image_id")}
        if "binaries_sha256" in t:
            got = binary_sha256(t["image"], list(t["binaries_sha256"]))
            if got != t["binaries_sha256"]:
                raise LocalnetError(f"{t['image']}: binaries differ from the lock: {got}")
    return result


# ------------------------------------------------------------------ create / start / stop


def compose_cmd(cfg):
    cmd = [DOCKER, "compose", "--env-file", os.path.join(cfg["dir"], "compose.env")]
    for f in cfg["compose_files"]:
        cmd += ["-f", f]
    return cmd


def load_cfg(d):
    p = os.path.join(os.path.abspath(d), CONFIG_NAME)
    if not os.path.exists(p):
        raise LocalnetError(f"{p} missing: run `create` first")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def cmd_create(d, src, lock, project, rpc_port_base, subnet_prefix, chain_id, heartbeat):
    d = os.path.abspath(d)
    verify_source(src, lock)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,30}", project):
        raise LocalnetError("--project: lower-case letters, digits, - and _")
    if project in ("yapnet",):
        raise LocalnetError("--project yapnet is YapChain's default; use a YapBet-specific name")
    taken = run([DOCKER, "network", "ls", "--format", "{{.Name}}"]).stdout.split()
    if project in taken:
        raise LocalnetError(f"a docker network named {project} already exists")
    for n in taken:
        sub = run([DOCKER, "network", "inspect", n, "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}"]).stdout
        if f"{subnet_prefix}.0/24" in sub.split():
            raise LocalnetError(f"subnet {subnet_prefix}.0/24 is used by docker network {n}")
    check_images(lock)
    env = dict(os.environ)
    env["YAPCHAIN_IMAGE"] = lock["build"]["targets"]["yapchain"]["image"]
    env["COMETBFT_IMAGE"] = lock["build"]["targets"]["cometbft"]["image"]
    ln = lock["localnet"]
    cmd = [
        sys.executable,
        "-I",
        os.path.join(src, ln["tool"]),
        "localnet",
        "--dir",
        d,
        "--validators",
        str(ln["validators"]),
        "--full-nodes",
        str(ln["full_nodes"]),
        "--chain-id",
        chain_id,
        "--project",
        project,
        "--rpc-port-base",
        str(rpc_port_base),
        "--subnet-prefix",
        subnet_prefix,
        "--heartbeat",
        heartbeat,
    ]
    t0 = time.monotonic()
    r = run(cmd, env=env)
    created = json.loads(r.stdout)
    with open(os.path.join(d, "network.json"), encoding="utf-8") as f:
        net = json.load(f)
    own = ln["own_node"]
    cfg = {
        "schema": 1,
        "dir": d,
        "source": os.path.abspath(src),
        "commit": lock["commit"],
        "project": project,
        "network": project,
        "subnet_prefix": subnet_prefix,
        "chain_id": created["chain_id"],
        "genesis_hash": created["genesis_hash"],
        "genesis_sha256": created["genesis_sha256"],
        "heartbeat": heartbeat,
        "yapchain_image": env["YAPCHAIN_IMAGE"],
        "cometbft_image": env["COMETBFT_IMAGE"],
        "compose_files": [os.path.join(src, f) for f in ln["compose_files"]],
        "own_node": own,
        "nodes": {n: {"rpc": v["rpc"], "ip": v["ip"], "role": v["role"]} for n, v in net["nodes"].items()},
        "wallet": net["wallet"],
        "password_file": net["password_file"],
        "addresses": net["addresses"],
        "uid": net["uid"],
        "gid": net["gid"],
    }
    with open(os.path.join(d, CONFIG_NAME), "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    marker = {
        "purpose": "YapBet localnet test wallet: dev-only keys created by yapnode.py localnet; never real keys",
        "chain_id": cfg["chain_id"],
        "genesis_hash": cfg["genesis_hash"],
        "wallet": cfg["wallet"],
        "password_file": cfg["password_file"],
    }
    with open(os.path.join(d, MARKER_NAME), "w", encoding="utf-8") as f:
        json.dump(marker, f, indent=2)
    write_gateway_config(cfg)
    log(f"created {d} (chain id {cfg['chain_id']}, genesis {cfg['genesis_hash']}) in {time.monotonic() - t0:.1f}s")
    return cfg


def write_gateway_config(cfg, key_name="alice"):
    """``<dir>/yapbet-gateway.toml`` for ``yapbet-gateway check|serve`` against this localnet (dev wallet only)."""
    own = cfg["nodes"][cfg["own_node"]]["rpc"]
    text = (
        "# generated by gateway/localnet/yapchain_localnet.py for a LOCALNET (dev/test wallet only)\n"
        f'[network]\nchain_id = "{cfg["chain_id"]}"\ngenesis_hash = "{cfg["genesis_hash"]}"\nrpc_url = "{own}"\n\n'
        f'[pin]\nlock = "{LOCK}"\n\n'
        f'[cli]\nimage = "{cfg["yapchain_image"]}"\n\n'
        f'[journal]\npath = "{os.path.join(cfg["dir"], "gateway-journal.jsonl")}"\n\n'
        f'[signing]\nmode = "dev-test-wallet"\nwallet_dir = "{cfg["wallet"]}"\n'
        f'password_file = "{cfg["password_file"]}"\nkey_name = "{key_name}"\n'
    )
    path = os.path.join(cfg["dir"], "yapbet-gateway.toml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def rpc(url, path, timeout=3.0):
    with urllib.request.urlopen(url + path, timeout=timeout) as r:
        return json.loads(r.read())


def abci_chain(url, timeout=3.0):
    j = rpc(url, '/abci_query?path="/chain"', timeout)
    resp = j["result"]["response"]
    if resp.get("code", 0) != 0:
        raise LocalnetError(f"/chain: code {resp.get('code')} {resp.get('log')}")
    return json.loads(base64.b64decode(resp["value"]))


def node_status(cfg):
    rows = {}
    for n, v in cfg["nodes"].items():
        try:
            st = rpc(v["rpc"], "/status")["result"]
            rows[n] = {
                "height": int(st["sync_info"]["latest_block_height"]),
                "time": st["sync_info"]["latest_block_time"],
                "catching_up": st["sync_info"]["catching_up"],
                "network": st["node_info"]["network"],
            }
        except (OSError, urllib.error.URLError, KeyError, ValueError) as e:
            rows[n] = {"error": str(e)}
    return rows


def cmd_wait(cfg, timeout=180.0):
    t0 = time.monotonic()
    deadline = t0 + timeout
    last = None
    while time.monotonic() < deadline:
        rows = node_status(cfg)
        last = rows
        ok = all("error" not in r and r["height"] >= 1 and r["network"] == cfg["chain_id"] for r in rows.values())
        own = rows.get(cfg["own_node"], {})
        if ok and not own.get("catching_up", True):
            try:
                ch = abci_chain(cfg["nodes"][cfg["own_node"]]["rpc"])
            except OSError, urllib.error.URLError, LocalnetError, KeyError, ValueError:
                ch = None
            if ch and ch["chain_id"] == cfg["chain_id"] and ch["genesis_hash"] == cfg["genesis_hash"]:
                took = time.monotonic() - t0
                log(f"ready in {took:.1f}s: " + ", ".join(f"{n}@{r['height']}" for n, r in rows.items()))
                return took
        time.sleep(0.5)
    raise LocalnetError(f"not ready after {timeout}s: {json.dumps(last)}")


def cmd_start(cfg, timeout):
    t0 = time.monotonic()
    run(compose_cmd(cfg) + ["up", "-d"])
    waited = cmd_wait(cfg, timeout)
    took = time.monotonic() - t0
    log(f"started in {took:.1f}s (compose up + readiness)")
    return {"start_seconds": round(took, 1), "ready_wait_seconds": round(waited, 1)}


def services_of(nodes):
    out = []
    for n in nodes:
        out += [n, f"{n}-yapd"]
    return out


def cmd_node(cfg, action, nodes):
    if action in ("stop", "start"):
        run(compose_cmd(cfg) + [action, *services_of(nodes)])
    elif action in ("pause", "unpause"):
        run(compose_cmd(cfg) + [action, *nodes])  # the CometBFT container only: RPC and P2P freeze
    else:
        raise LocalnetError(f"unknown node action {action}")


def cmd_stop(cfg):
    run(compose_cmd(cfg) + ["stop"])


def cmd_destroy(d):
    d = os.path.abspath(d)
    try:
        cfg = load_cfg(d)
    except LocalnetError:
        cfg = None
    if cfg is not None:
        run(compose_cmd(cfg) + ["down", "--remove-orphans", "--timeout", "20"], check=False)
    if os.path.exists(os.path.join(d, "network.json")):
        shutil.rmtree(d)
        log(f"removed {d}")


def main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--lock", default=LOCK)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--src", required=True)
    b = sub.add_parser("build")
    b.add_argument("--src", required=True)
    b.add_argument("--out")
    b.add_argument("--no-cache", action="store_true")
    c = sub.add_parser("create")
    c.add_argument("--dir", required=True)
    c.add_argument("--src", required=True)
    c.add_argument("--project", default="yapbetln")
    c.add_argument("--rpc-port-base", type=int, default=38657)
    c.add_argument("--subnet-prefix", default="172.31.243")
    c.add_argument("--chain-id", default="yapbet-localnet-1")
    c.add_argument("--heartbeat", default=None, help="create_empty_blocks_interval (default: the lock's)")
    for name in ("start", "wait"):
        s = sub.add_parser(name)
        s.add_argument("--dir", required=True)
        s.add_argument("--timeout", type=float, default=180.0)
    for name in ("status", "stop", "destroy", "gateway-config"):
        s = sub.add_parser(name)
        s.add_argument("--dir", required=True)
    n = sub.add_parser("node")
    n.add_argument("--dir", required=True)
    g = n.add_mutually_exclusive_group(required=True)
    for a in ("stop", "start", "pause", "unpause"):
        g.add_argument(f"--{a}", dest="action", action="store_const", const=a)
    n.add_argument("nodes", nargs="+")
    a = p.parse_args(argv)
    try:
        lock = load_lock(a.lock)
        if a.cmd == "fetch":
            print(cmd_fetch(a.src, lock))
        elif a.cmd == "build":
            print(json.dumps(cmd_build(a.src, lock, a.out, a.no_cache), indent=2))
        elif a.cmd == "create":
            hb = a.heartbeat or lock["localnet"]["heartbeat"]
            cfg = cmd_create(a.dir, a.src, lock, a.project, a.rpc_port_base, a.subnet_prefix, a.chain_id, hb)
            print(os.path.join(cfg["dir"], CONFIG_NAME))
        elif a.cmd == "start":
            print(json.dumps(cmd_start(load_cfg(a.dir), a.timeout)))
        elif a.cmd == "wait":
            print(json.dumps({"ready_wait_seconds": round(cmd_wait(load_cfg(a.dir), a.timeout), 1)}))
        elif a.cmd == "status":
            print(json.dumps(node_status(load_cfg(a.dir)), indent=2))
        elif a.cmd == "node":
            cmd_node(load_cfg(a.dir), a.action, a.nodes)
        elif a.cmd == "gateway-config":
            print(write_gateway_config(load_cfg(a.dir)))
        elif a.cmd == "stop":
            cmd_stop(load_cfg(a.dir))
        elif a.cmd == "destroy":
            cmd_destroy(a.dir)
    except (LocalnetError, OSError, KeyError, ValueError) as e:
        print(f"yapchain_localnet: error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
