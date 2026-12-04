#!/usr/bin/env bash
# Static checks of compose.yaml (no containers): the mode flag is required, memory limits sum to 768 / 1024 MiB,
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
APP_UID=1000
ENV
export SECRETS_DIR="$W"
dc() { docker compose -f "$D/compose.yaml" "$@"; }
fails=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fails=$((fails+1)); }

grep -v '^YAPBET_DEPLOYMENT_MODE' "$W/env" > "$W/env.nomode"
if dc --env-file "$W/env.nomode" config -q 2>"$W/err"; then bad "stack starts without YAPBET_DEPLOYMENT_MODE"; else grep -q YAPBET_DEPLOYMENT_MODE "$W/err" && ok "YAPBET_DEPLOYMENT_MODE is required"; fi
for prof in 768 1024; do
  extra=(); [[ $prof == 1024 ]] && extra=(--env-file "$D/profiles/mem-1024.env")
  dc --env-file "$W/env" "${extra[@]}" config --format json | python3 -c '
import json, sys
want = int(sys.argv[1]); cfg = json.load(sys.stdin); svc = cfg["services"]
tot = sum(int(svc[n]["mem_limit"]) for n in ("postgres", "api", "worker", "caddy")) // 2**20
assert tot == want, f"sum {tot} != {want}"
assert all(svc[n]["mem_limit"] == svc[n]["memswap_limit"] for n in ("postgres", "api", "worker", "caddy")), "swap allowed"
' "$prof" && ok "memory limits of postgres+api+worker+caddy sum to $prof MiB, no swap" || bad "memory sum for $prof"
done
dc --env-file "$W/env" --profile ops config --format json | python3 -c '
import json, sys, re
cfg = json.load(sys.stdin); svc = cfg["services"]
assert not [n for n in svc if re.search(r"gateway|node|yapd|cometbft|chain", n)], "chain service present"
blob = json.dumps(cfg).lower()
assert "yapchain" not in blob and "gateway_database" not in blob and "_chain_" not in blob, "chain wiring present"
pub = [n for n, s in svc.items() if s.get("ports")]
assert pub == ["caddy"], pub
for n in ("api", "worker", "postgres", "caddy"):
    img = svc[n]["image"]
    assert "@sha256:" in img or n in ("api", "worker"), (n, img)
assert svc["api"]["user"].split(":")[0] != "0"
assert cfg["networks"]["db"]["internal"] is True
' && ok "no chain service/variable; only caddy publishes ports; pinned digests; non-root app; db network internal" || bad "structure"
[[ $fails -eq 0 ]] && echo "RESULT: PASS" || echo "RESULT: FAIL ($fails)"; exit $fails
