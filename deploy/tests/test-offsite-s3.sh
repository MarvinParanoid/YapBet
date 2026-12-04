#!/usr/bin/env bash
# Off-host backup test against a LOCAL S3-compatible server (MinIO, pinned by digest) with Object Lock:
#   1. an encrypted backup set is uploaded by backup.sh through the real `rclone:` target (rclone itself runs as a pinned
#      container behind a PATH shim), together with the signed audit heads (append-only, BACKUP_OFFSITE_HEADS)
#   2. the local copy is deleted and the set is downloaded from the bucket with the least-privilege key: the restore
#      drill (checksums, age decrypt, pg_restore, migrate check, invariant check --full, audit chain, API smoke) must pass
#   3. the age decryption key is NOT in the bucket, NOT in the local backup dir and not beside either (asserted)
#   4. WORM: the bucket is created with Object Lock (COMPLIANCE default retention) and versioning; the application's
#      credentials (put/get/list, no delete, no retention/bypass actions) cannot delete a locked audit head, an overwrite
#      leaves the locked original version intact and readable, `rclone --immutable` refuses a modified head, and even
#      the bucket root user cannot delete the locked version
# Evidence under $EVIDENCE_DIR (default ~/Projects/YapBet-evidence/alpha-512/tests). Own compose project, own docker network.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"; D="$REPO/deploy"
EVID="${EVIDENCE_DIR:-$HOME/Projects/YapBet-evidence/alpha-512/tests}"
RUN="offsite-s3-test-$(date -u +%Y%m%dT%H%M%SZ)"; W="$EVID/$RUN"; mkdir -p "$W/backups" "$W/state" "$W/bin" "$W/dump"
exec > >(tee -a "$W/test.log") 2>&1
PROJECT="${TEST_PROJECT:-yb512s3}"; IMAGE="${TEST_IMAGE:-yapbet-app:alpha512}"; SUBNET_OCTET=97; HTTP_PORT_TEST=18097
docker image inspect "$IMAGE" >/dev/null 2>&1 || docker build -q -f "$D/Dockerfile" -t "$IMAGE" "$REPO"
MINIO_IMG="cgr.dev/chainguard/minio@sha256:33c0bd052ced5ed23feb802e08c43dc241129ceeccec4182be87fdfb7cccfcf7"
MC_IMG="cgr.dev/chainguard/minio-client@sha256:9abedf61361866087ac894c4b763498cbcaca1222f76a30f4abad500826d95cd"
RCLONE_IMG="rclone/rclone@sha256:74c51b8817e5431bd6d7ed27cb2a50d8ee78d77f6807b72a41ef6f898845942b"
for i in "$MINIO_IMG" "$MC_IMG" "$RCLONE_IMG"; do docker image inspect "$i" >/dev/null 2>&1 || docker pull -q "$i" >/dev/null; done
NET="$PROJECT-s3net"; MINIO="$PROJECT-minio"; BUCKET=yapbet-offsite
ROOT_U="root-$(openssl rand -hex 4)"; ROOT_P="$(openssl rand -hex 16)"; APP_U="yapbet-writer"; APP_P="$(openssl rand -hex 16)"
source "$D/tests/lib-test-stack.sh"; make_env
fails=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fails=$((fails+1)); }
cleanup() { teardown; docker rm -f -v "$MINIO" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; scrub_work; rm -rf "$W/dump"; }
trap cleanup EXIT

echo "== MinIO (Object Lock bucket, versioning, default COMPLIANCE retention, least-privilege user) =="
docker network create "$NET" >/dev/null
docker run -d --name "$MINIO" --network "$NET" --network-alias minio --tmpfs /data:rw,mode=1777 --memory 512m \
  -e MINIO_ROOT_USER="$ROOT_U" -e MINIO_ROOT_PASSWORD="$ROOT_P" "$MINIO_IMG" server /data >/dev/null
mc() { docker run --rm --network "$NET" --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -e "MC_HOST_admin=http://$ROOT_U:$ROOT_P@minio:9000" -e "MC_HOST_writer=http://$APP_U:$APP_P@minio:9000" -v "$W:$W" "$MC_IMG" "$@"; }
for _ in $(seq 1 40); do mc ls admin >/dev/null 2>&1 && break; sleep 1; done
mc mb --with-lock "admin/$BUCKET" >/dev/null
mc retention set --default COMPLIANCE 1d "admin/$BUCKET" >/dev/null
cat > "$W/writer-policy.json" <<JSON
{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":["s3:GetBucketLocation","s3:ListBucket","s3:ListBucketVersions"],"Resource":["arn:aws:s3:::$BUCKET"]},
 {"Effect":"Allow","Action":["s3:PutObject","s3:GetObject","s3:GetObjectVersion"],"Resource":["arn:aws:s3:::$BUCKET/*"]}]}
JSON
mc admin policy create admin yapbet-writer "$W/writer-policy.json" >/dev/null
mc admin user add admin "$APP_U" "$APP_P" >/dev/null
mc admin policy attach admin yapbet-writer --user "$APP_U" >/dev/null
mc retention info --default "admin/$BUCKET" | grep -qi compliance && ok "bucket default retention COMPLIANCE" || bad "default retention"
mc version info "admin/$BUCKET" | grep -qi enabled && ok "versioning enabled (object lock bucket)" || bad "versioning"

cat > "$W/bin/rclone" <<SHIM
#!/usr/bin/env bash
exec docker run --rm --network "$NET" --user "$(id -u):$(id -g)" -e HOME=/tmp \\
  -e RCLONE_CONFIG_S3_TYPE=s3 -e RCLONE_CONFIG_S3_PROVIDER=Minio -e RCLONE_CONFIG_S3_ENDPOINT=http://minio:9000 \\
  -e RCLONE_CONFIG_S3_ACCESS_KEY_ID="$APP_U" -e RCLONE_CONFIG_S3_SECRET_ACCESS_KEY="$APP_P" -e RCLONE_CONFIG_S3_REGION=us-east-1 \\
  -v "$W:$W" "$RCLONE_IMG" "\$@"
SHIM
chmod 0700 "$W/bin/rclone"; export PATH="$W/bin:$PATH"
cat >> "$W/env" <<ENV
BACKUP_OFFSITE=rclone:s3:$BUCKET/backups
BACKUP_OFFSITE_HEADS=rclone:s3:$BUCKET/audit-heads
ENV

echo "== stack, seed, a signed audit head =="
bring_up; seed
dc restart worker >/dev/null
for _ in $(seq 1 45); do ls "$W"/audit-heads/audit-head-*.json >/dev/null 2>&1 && break; sleep 2; done
HEAD="$(ls "$W"/audit-heads/audit-head-*.json | head -1)"; HEADNAME="$(basename "$HEAD")"
[[ -f "$HEAD" ]] && ok "worker wrote $HEADNAME" || { bad "no audit head"; exit 1; }
HEAD_SHA="$(sha256sum "$HEAD" | cut -d' ' -f1)"

echo "== 1. backup.sh uploads the encrypted set and the heads through the rclone: target =="
"$D/backup/backup.sh" && ok "backup.sh exit 0 (set + heads pushed)" || bad "backup.sh failed"
SET="$(ls -d "$W"/backups/daily/yapbet-* | tail -1)"; NAME="$(basename "$SET")"
listing="$(mc ls "admin/$BUCKET/backups/$NAME/")"
for f in "$NAME.dump.age" "$NAME.globals.sql.age" manifest.json SHA256SUMS; do grep -q "$f" <<<"$listing" && ok "bucket holds backups/$NAME/$f" || bad "missing $f in the bucket"; done
mc ls "admin/$BUCKET/audit-heads/" | grep -q "$HEADNAME" && ok "bucket holds audit-heads/$HEADNAME" || bad "audit head not uploaded"

echo "== 2. full restore from the bucket (local copies deleted first), with the least-privilege key =="
rm -rf "$W/backups/daily" "$W/from-s3"; mkdir -p "$W/from-s3"
rclone copy --checksum "s3:$BUCKET/backups/$NAME" "$W/from-s3/$NAME" && ok "downloaded the set with the app credentials" || bad "download"
head -c 21 "$W/from-s3/$NAME/$NAME.dump.age" | grep -q "age-encryption.org" && ok "object is age ciphertext" || bad "object is not age-encrypted"
"$D/backup/restore-drill.sh" --identity "$W/backup.age.identity" --set "$W/from-s3/$NAME" && ok "restore drill passed from the downloaded object" || bad "restore drill FAILED"

echo "== 2b. restore.sh: the REAL restore of the downloaded set into the stack's own volume =="
export ENV_FILE="$W/env" COMPOSE_OVERRIDE="$D/tests/compose.smtp-sink.yaml" SMTP_SINK_DIR="$W/smtp"
psql_admin() { dc exec -T postgres psql -U postgres -d yapbet -X -Atc "$1"; }
pg_before="$(psql_admin 'SELECT count(*) FROM yapbet.ledger_account')"
psql_admin "UPDATE yapbet.app_user SET display_name = 'x' WHERE false" >/dev/null || true
"$D/backup/restore.sh" --identity "$W/backup.age.identity" --set "$W/from-s3/$NAME" --yes-destroy-pgdata \
  && ok "restore.sh restored the stack from the downloaded set" || bad "restore.sh failed"
[[ "$(psql_admin 'SELECT count(*) FROM yapbet.ledger_account')" == "$pg_before" ]] && ok "restored ledger accounts equal the pre-restore count ($pg_before)" || bad "ledger account count differs after restore"
[[ "$(dc ps --format '{{.Service}}={{.Health}}' | grep -c healthy)" -ge 3 ]] && ok "postgres, api and worker healthy after the restore" || bad "stack not healthy after restore"

echo "== 3. the decryption key is nowhere near the bucket or the backups =="
mc mirror --quiet "admin/$BUCKET" "$W/dump" >/dev/null
if grep -rIl "AGE-SECRET-KEY" "$W/dump" "$W/from-s3" "$W/backups" 2>/dev/null | grep -q .; then bad "an age identity is inside the bucket dump or the backup dirs"; else ok "no AGE-SECRET-KEY in the bucket dump, the downloaded set or the local backup dir"; fi
if find "$W/dump" "$W/from-s3" "$W/backups" -iname '*identity*' -o -iname '*.key' | grep -q .; then bad "key-like file names beside the backups"; else ok "no identity/key file names in the bucket or beside the backups"; fi
case "$W/backup.age.identity" in "$W/backups"/*|"$W/dump"/*|"$W/from-s3"/*) bad "identity stored under a backup path";; *) ok "identity lives outside the backup dir (test: $W/backup.age.identity; production: offline escrow)";; esac
grep -q "AGE-SECRET-KEY" "$W/secrets/backup.age.recipients" && bad "recipients file holds a secret key" || ok "secrets/backup.age.recipients holds public keys only"

echo "== 4. WORM: the app credentials cannot overwrite or delete a locked audit head =="
vid() { mc ls --versions --json "admin/$BUCKET/audit-heads/$HEADNAME" | python3 -c 'import sys,json;print([json.loads(l)["versionId"] for l in sys.stdin if l.strip()][-1])'; }
V1="$(vid)"; echo "locked original version: $V1"
mc retention info --version-id "$V1" "admin/$BUCKET/audit-heads/$HEADNAME" 2>&1 | grep -qi compliance && ok "the head is under COMPLIANCE retention (default retention applied on upload)" || bad "head not locked"
if mc rm "writer/$BUCKET/audit-heads/$HEADNAME" >"$W/neg1.out" 2>&1; then bad "app credentials DELETED the head"; else ok "delete with the app credentials refused: $(tail -1 "$W/neg1.out" | cut -c1-100)"; fi
if mc rm --version-id "$V1" "writer/$BUCKET/audit-heads/$HEADNAME" >"$W/neg2.out" 2>&1; then bad "app credentials deleted the locked VERSION"; else ok "delete of the locked version with the app credentials refused"; fi
if mc retention clear --version-id "$V1" "writer/$BUCKET/audit-heads/$HEADNAME" >"$W/neg3.out" 2>&1; then bad "app credentials cleared the retention"; else ok "retention change with the app credentials refused (no PutObjectRetention / bypass)"; fi
if mc rm --version-id "$V1" --bypass "admin/$BUCKET/audit-heads/$HEADNAME" >"$W/neg4.out" 2>&1; then bad "even COMPLIANCE retention was bypassed by the bucket root"; else ok "even the bucket root cannot delete the locked version (COMPLIANCE): $(tail -1 "$W/neg4.out" | cut -c1-90)"; fi
echo '{"forged":"head"}' > "$W/forged.json"
if mc cp "$W/forged.json" "writer/$BUCKET/audit-heads/$HEADNAME" >"$W/ow.out" 2>&1; then
  n="$(mc ls --versions --json "admin/$BUCKET/audit-heads/$HEADNAME" | grep -c versionId)"
  [[ "$n" -ge 2 ]] && ok "an overwrite only ADDED a version ($n versions of one head name = tamper signal); the original stays" || bad "overwrite replaced the object"
else ok "overwrite with the app credentials refused"; fi
got="$(mc cat --version-id "$V1" "admin/$BUCKET/audit-heads/$HEADNAME" | sha256sum | cut -d' ' -f1)"
[[ "$got" == "$HEAD_SHA" ]] && ok "the locked original version is intact and byte-identical" || bad "original version content changed"
echo '{"tampered":true}' >> "$HEAD"      # the host-side copy is modified: the append-only push must refuse
mkdir -p "$SET"; cp -a "$W/from-s3/$NAME/." "$SET/"
if "$D/backup/offsite.sh" "$SET" >"$W/imm.out" 2>&1; then bad "rclone --immutable accepted a modified head"; else ok "append-only head push refuses a modified head: $(grep -iE 'immutable|differ|ERROR' "$W/imm.out" | tail -1 | cut -c1-110)"; fi

[[ $fails -eq 0 ]] && echo "RESULT: PASS  evidence: $W" || echo "RESULT: FAIL ($fails)  evidence: $W"
exit $fails
