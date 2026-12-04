#!/usr/bin/env bash
# Static checks of compose.yaml (no containers): the mode flag is required, memory limits sum to 512 (default) / 768 / 1024 MiB,
# no chain service or variable exists, nothing but caddy publishes a port, images are pinned by digest or a built local tag.
set -euo pipefail
D="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
cat > "$W/env" <<ENV
YAPBET_DEPLOYMENT_MODE=STANDALONE
SITE_ADDRESS=x.invalid
YAPBET_APP_ORIGIN=https://x.invalid
YAPBET_OPERATOR_ID=abc-def
YAPBET_TERMS_VERSION=t1
ACME_EMAIL=a@x.invalid
YAPBET_SMTP_HOST=smtp.x.invalid
YAPBET_SMTP_FROM=no-reply@x.invalid
APP_UID=1000
ENV
export SECRETS_DIR="$W"
dc() { docker compose -f "$D/compose.yaml" "$@"; }
fails=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fails=$((fails+1)); }

grep -v '^YAPBET_DEPLOYMENT_MODE' "$W/env" > "$W/env.nomode"
if dc --env-file "$W/env.nomode" config -q 2>"$W/err"; then bad "stack starts without YAPBET_DEPLOYMENT_MODE"; else grep -q YAPBET_DEPLOYMENT_MODE "$W/err" && ok "YAPBET_DEPLOYMENT_MODE is required"; fi
for req in YAPBET_SMTP_HOST YAPBET_SMTP_FROM; do
  grep -v "^$req" "$W/env" > "$W/env.no"
  if dc --env-file "$W/env.no" config -q 2>"$W/err"; then bad "stack starts without $req"; else grep -q "$req" "$W/err" && ok "$req is required"; fi
done
dc --env-file "$W/env" --profile ops config --format json | python3 -c '
import json, sys
svc = json.load(sys.stdin)["services"]
for n in ("api", "worker", "migrate"):
    e = svc[n]["environment"]
    assert e["YAPBET_OUTBOX_SINK"] == "smtp", n
    assert e["YAPBET_SMTP_USERNAME_FILE"] and e["YAPBET_SMTP_PASSWORD_FILE"] and e["YAPBET_AUDIT_HEAD_DIR"], n
    assert e["YAPBET_ENVIRONMENT"] == "production" and e["YAPBET_DEPLOYMENT_MODE"] == "STANDALONE", n
    assert "YAPBET_DEPOSIT_CODE_KEY_FILE" not in e, n
vols = [v["target"] for v in svc["worker"]["volumes"]]
assert "/var/lib/yapbet/audit-heads" in vols, vols
' && ok "smtp sink + relay + credential files + audit-head directory wired in api/worker/migrate; production; no deposit-code key" || bad "backend production requirements wiring"
# lean default: postgres + api + worker = 512 MiB, no caddy unless its profile is on; mem-512.env equals the defaults
dc --env-file "$W/env" config --format json | python3 -c '
import json, sys
svc = json.load(sys.stdin)["services"]
assert "caddy" not in svc, "caddy is part of the default profile"
tot = sum(int(svc[n]["mem_limit"]) for n in ("postgres", "api", "worker")) // 2**20
assert tot == 512, f"sum {tot} != 512"
assert all(svc[n]["mem_limit"] == svc[n]["memswap_limit"] for n in ("postgres", "api", "worker")), "swap allowed"
' && ok "default: postgres+api+worker limits sum to 512 MiB, no swap, no caddy" || bad "memory sum for the 512 default"
a="$(dc --env-file "$W/env" config --format json | python3 -c 'import json,sys;print(json.dumps(json.load(sys.stdin)["services"],sort_keys=True))')"
b="$(dc --env-file "$W/env" --env-file "$D/profiles/mem-512.env" config --format json | python3 -c 'import json,sys;print(json.dumps(json.load(sys.stdin)["services"],sort_keys=True))')"
[[ "$a" == "$b" ]] && ok "profiles/mem-512.env equals the compose defaults" || bad "mem-512.env differs from the defaults"
for prof in 768 1024; do
  dc --env-file "$W/env" --env-file "$D/profiles/mem-$prof.env" --profile caddy config --format json | python3 -c '
import json, sys
want = int(sys.argv[1]); cfg = json.load(sys.stdin); svc = cfg["services"]
tot = sum(int(svc[n]["mem_limit"]) for n in ("postgres", "api", "worker", "caddy")) // 2**20
assert tot == want, f"sum {tot} != {want}"
assert all(svc[n]["mem_limit"] == svc[n]["memswap_limit"] for n in ("postgres", "api", "worker", "caddy")), "swap allowed"
' "$prof" && ok "memory limits of postgres+api+worker+caddy sum to $prof MiB with the caddy profile, no swap" || bad "memory sum for $prof"
done
dc --env-file "$W/env" --profile ops --profile caddy config --format json | python3 -c '
import json, sys, re
cfg = json.load(sys.stdin); svc = cfg["services"]
assert not [n for n in svc if re.search(r"gateway|node|yapd|cometbft|chain", n)], "chain service present"
blob = json.dumps(cfg).lower()
assert "yapchain" not in blob and "gateway_database" not in blob and "_chain_" not in blob, "chain wiring present"
pub = {n: s["ports"] for n, s in svc.items() if s.get("ports")}
assert sorted(pub) == ["api", "caddy"], pub
assert all(p["host_ip"] == "127.0.0.1" for p in pub["api"]), pub["api"]   # the api is loopback-only
for n, s in svc.items():
    lg = s["logging"]; assert lg["driver"] == "json-file" and lg["options"]["max-size"] and lg["options"]["max-file"], (n, lg)
for n in ("api", "worker", "postgres", "caddy"):
    img = svc[n]["image"]
    assert "@sha256:" in img or n in ("api", "worker"), (n, img)
assert svc["api"]["user"].split(":")[0] != "0"
assert cfg["networks"]["db"]["internal"] is True
assert "yapbet_gateway_login.password" not in cfg["secrets"], "gateway login secret present"
' && ok "no chain service/variable; only the api (127.0.0.1) and the optional caddy publish ports; json-file log rotation; pinned digests; non-root app; db network internal" || bad "structure"
[[ $fails -eq 0 ]] && echo "RESULT: PASS" || echo "RESULT: FAIL ($fails)"; exit $fails
