#!/bin/sh
set -eu

container_engine="${2:-docker}"
case "$container_engine" in docker|podman) ;; *) echo "Unsupported container engine" >&2; exit 2 ;; esac
engine() {
  if [ "$container_engine" = podman ]; then
    podman --remote=false "$@"
  else
    docker "$@"
  fi
}


image="${1:-knowledge-vault-backup:ci}"
work_dir="$(mktemp -d)"
database_container_name="knowledge-vault-backup-test-$$"
database_container=""
script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

cleanup() {
  status=$?
  trap - EXIT INT TERM
  # Only the exact ID returned by our successful creation; a name collision must not
  # select or stop an unrelated container on a shared development Docker Engine.
  if [ -n "${database_container}" ]; then
    engine rm --force "${database_container}" >/dev/null 2>&1 || true
  fi
  engine run --rm --user 0:0 \
    --volume "${work_dir}:/cleanup" \
    --entrypoint rm "${image}" \
    -rf /cleanup/repository /cleanup/restore /cleanup/recovery >/dev/null 2>&1 || true
  rm -rf "${work_dir}" || true
  exit "${status}"
}
trap cleanup EXIT INT TERM

mkdir -p "${work_dir}/repository" "${work_dir}/restore" "${work_dir}/secrets"
chmod 0777 "${work_dir}"
chmod 0755 "${work_dir}/secrets"
chmod 0777 "${work_dir}/repository" "${work_dir}/restore"
printf '%s\n' 'disposable-backup-password' >"${work_dir}/secrets/password"
chmod 0444 "${work_dir}/secrets/password"
printf '%s\n' 'local all all trust' 'hostssl all all 127.0.0.1/32 scram-sha-256' \
  'hostssl all all ::1/128 scram-sha-256' >"${work_dir}/secrets/pg_hba.conf"
chmod 0644 "${work_dir}/secrets/pg_hba.conf"

# Generate test-only identities inside the exact image under test. The server certificate
# names the loopback IP used below; the second certificate is deliberately untrusted.
engine run --rm --user 0:0 --volume "${work_dir}/secrets:/secrets" \
  --entrypoint sh "${image}" -ec '
    openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 \
      -addext subjectAltName=IP:127.0.0.1 -keyout /secrets/server.key \
      -out /secrets/server.crt >/dev/null 2>&1
    openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=untrusted \
      -keyout /secrets/untrusted.key -out /secrets/untrusted.crt >/dev/null 2>&1
    chown 999:999 /secrets/server.key
    chmod 0600 /secrets/server.key
    chmod 0644 /secrets/server.crt /secrets/untrusted.crt
  '

database_container=$(engine run --detach --name "${database_container_name}" \
  --env POSTGRES_USER=knowledge_vault \
  --env POSTGRES_PASSWORD=disposable-database-password \
  --env POSTGRES_DB=knowledge_vault \
  --volume "${work_dir}/secrets:/tls:ro" \
  pgvector/pgvector:0.8.1-pg17-trixie@sha256:137f044b0efe3d57f39b972b9b53641b1f2045b99d879e298bbf514a25787dcf \
  -c ssl=on -c ssl_cert_file=/tls/server.crt -c ssl_key_file=/tls/server.key \
  -c hba_file=/tls/pg_hba.conf \
  )

sh "${script_dir}/wait_for_postgres_database.sh" \
  "${database_container}" knowledge_vault knowledge_vault "${container_engine}"

# Exercise the exact client against verified TLS, including rejection of an untrusted
# CA and of incorrect database credentials. Do not rely on a successful TCP handshake.
tls_connection='postgresql://knowledge_vault:disposable-database-password@127.0.0.1:5432/knowledge_vault?sslmode=verify-full&sslrootcert=/secrets/server.crt'
tls_active="$(engine run --rm --network "container:${database_container}" \
  --volume "${work_dir}/secrets:/secrets:ro" --entrypoint psql "${image}" \
  "${tls_connection}" -At -c 'SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()')"
test "${tls_active}" = t
if engine run --rm --network "container:${database_container}" \
  --volume "${work_dir}/secrets:/secrets:ro" --entrypoint psql "${image}" \
  'postgresql://knowledge_vault:disposable-database-password@127.0.0.1:5432/knowledge_vault?sslmode=verify-full&sslrootcert=/secrets/untrusted.crt' \
  -c 'SELECT 1' >/dev/null 2>&1; then
  echo 'untrusted database certificate was accepted' >&2
  exit 1
fi
if engine run --rm --network "container:${database_container}" \
  --volume "${work_dir}/secrets:/secrets:ro" --entrypoint psql "${image}" \
  'postgresql://knowledge_vault:wrong-password@127.0.0.1:5432/knowledge_vault?sslmode=verify-full&sslrootcert=/secrets/server.crt' \
  -c 'SELECT 1' >/dev/null 2>&1; then
  echo 'incorrect database credentials were accepted' >&2
  exit 1
fi

engine exec "${database_container}" psql -v ON_ERROR_STOP=1 \
  -U knowledge_vault -d knowledge_vault \
  -c "CREATE TABLE backup_probe (id integer PRIMARY KEY, marker text NOT NULL);" \
  -c "INSERT INTO backup_probe VALUES (1, 'synthetic');" \
  -c "CREATE TABLE operational_heartbeats (name varchar(40) PRIMARY KEY, succeeded_at timestamptz NOT NULL DEFAULT now(), detail varchar(200));" \
  >/dev/null

engine run --rm \
  --volume "${work_dir}/repository:/repository" \
  --volume "${work_dir}/secrets:/secrets:ro" \
  --env RESTIC_PASSWORD_FILE=/secrets/password \
  --entrypoint restic \
  "${image}" init --repo /repository >/dev/null

# Run the job exactly as the chart does: read-only root filesystem with only /tmp writable.
# Three runs with a keep-one policy must leave one snapshot, proving that retention prunes.
run=0
while [ "${run}" -lt 3 ]; do
  run=$((run + 1))
  output="$(engine run --rm --read-only --tmpfs /tmp:rw,size=256m \
    --network "container:${database_container}" \
    --volume "${work_dir}/repository:/repository" \
    --volume "${work_dir}/secrets:/secrets:ro" \
    --env "DATABASE_URL=${tls_connection}" \
    --env RESTIC_REPOSITORY=/repository \
    --env RESTIC_PASSWORD_FILE=/secrets/password \
    --env BACKUP_KEEP_DAILY=1 \
    --env BACKUP_KEEP_WEEKLY=1 \
    --env BACKUP_KEEP_MONTHLY=1 \
    --env BACKUP_CHECK_SUBSET=100% \
    "${image}" 2>&1)"
  for stage in configuration scratch dump snapshot retention verification heartbeat; do
    printf '%s\n' "$output" | grep -Fx "backup stage=$stage status=started"
  done
  printf '%s\n' "$output" | grep -Fx "backup stage=complete status=success"
done

# A missing configuration must fail before touching the database or repository.
if output="$(engine run --rm --read-only --tmpfs /tmp:rw,size=256m \
  "${image}" 2>&1)"; then
  echo "backup accepted missing configuration" >&2
  exit 1
fi
printf '%s\n' "$output" | grep -E '^backup stage=configuration status=failed exit_code=[1-9][0-9]*$'

# Incorrect credentials must fail at dump, without reporting success.
if output="$(engine run --rm --read-only --tmpfs /tmp:rw,size=256m \
  --network "container:${database_container}" \
  --volume "${work_dir}/secrets:/secrets:ro" \
  --env "DATABASE_URL=postgresql://knowledge_vault:wrong-password@127.0.0.1:5432/knowledge_vault?sslmode=verify-full&sslrootcert=/secrets/server.crt" \
  --env RESTIC_REPOSITORY=/repository --env RESTIC_PASSWORD_FILE=/secrets/password \
  "${image}" 2>&1)"; then
  echo "backup accepted incorrect database credentials" >&2
  exit 1
fi
printf '%s\n' "$output" | grep -E '^backup stage=dump status=failed exit_code=[1-9][0-9]*$'
if printf '%s\n' "$output" | grep -F "backup stage=complete status=success"; then exit 1; fi

snapshot_count="$(engine run --rm \
  --volume "${work_dir}/repository:/repository" \
  --volume "${work_dir}/secrets:/secrets:ro" \
  --env RESTIC_PASSWORD_FILE=/secrets/password \
  --entrypoint restic \
  "${image}" snapshots --repo /repository --json | grep -o '"short_id"' | wc -l)"
if [ "${snapshot_count}" -ne 1 ]; then
  echo "retention kept ${snapshot_count} snapshots; expected exactly 1" >&2
  exit 1
fi

# Every successful run records a heartbeat for the watchdog.
heartbeat_count="$(engine exec "${database_container}" psql -At \
  -U knowledge_vault -d knowledge_vault \
  -c "SELECT count(*) FROM operational_heartbeats WHERE name = 'backup' AND succeeded_at > now() - interval '5 minutes';")"
test "${heartbeat_count}" = "1"

engine run --rm \
  --volume "${work_dir}/repository:/repository" \
  --volume "${work_dir}/restore:/restore" \
  --volume "${work_dir}/secrets:/secrets:ro" \
  --env RESTIC_PASSWORD_FILE=/secrets/password \
  --entrypoint restic \
  "${image}" restore latest --repo /repository --target /restore >/dev/null

dump_path="${work_dir}/restore/knowledge-vault.dump"
test -f "${dump_path}"

engine run --rm \
  --volume "${dump_path}:/restore/knowledge-vault.dump:ro" \
  --entrypoint pg_restore \
  "${image}" --list /restore/knowledge-vault.dump >/dev/null

engine exec "${database_container}" createdb \
  -U knowledge_vault knowledge_vault_restored
engine run --rm \
  --network "container:${database_container}" \
  --volume "${dump_path}:/restore/knowledge-vault.dump:ro" \
  --volume "${work_dir}/secrets:/secrets:ro" \
  --entrypoint pg_restore \
  "${image}" --no-owner --no-privileges \
  --dbname='postgresql://knowledge_vault:disposable-database-password@127.0.0.1:5432/knowledge_vault_restored?sslmode=verify-full&sslrootcert=/secrets/server.crt' \
  /restore/knowledge-vault.dump

row_count="$(engine exec "${database_container}" psql -At \
  -U knowledge_vault -d knowledge_vault_restored \
  -c "SELECT count(*) FROM backup_probe WHERE id = 1 AND marker = 'synthetic';")"
test "${row_count}" = "1"

# --- Pre-upgrade recovery point (issue #221) ------------------------------------------------
# A separate repository, seeded with synthetic timestamps, with a distinct database marker per
# state so that every claim is proved by restored content rather than by a snapshot listing.
recovery="${work_dir}/recovery"
mkdir -p "${recovery}/repository" "${recovery}/bin"
chmod 0777 "${recovery}" "${recovery}/repository"
chmod 0755 "${recovery}/bin"
# Fault injection: fail exactly one restic operation and delegate everything else.
cat >"${recovery}/bin/restic" <<'WRAPPER'
#!/bin/sh
case "${FAIL_RESTIC}:$*" in
  retention:"forget --tag "*) exit 1 ;;
  expiry:"forget --prune "*) exit 1 ;;
  listing:"snapshots "*) exit 1 ;;
esac
exec /usr/local/bin/restic "$@"
WRAPPER
chmod 0755 "${recovery}/bin/restic"

repo_run() {
  engine run --rm --volume "${recovery}/repository:/repository" \
    --volume "${work_dir}/secrets:/secrets:ro" \
    --env RESTIC_REPOSITORY=/repository --env RESTIC_PASSWORD_FILE=/secrets/password \
    "$@"
}
repo_restic() { repo_run --entrypoint restic "${image}" "$@"; }
# Extra arguments are engine options, for example --env NAME=value.
job() {
  repo_run --read-only --tmpfs /tmp:rw,size=256m --network "container:${database_container}" \
    --env "DATABASE_URL=${tls_connection}" --env BACKUP_CHECK_SUBSET=100% "$@" "${image}" 2>&1
}
old_job() {
  repo_run --read-only --tmpfs /tmp:rw,size=256m --network "container:${database_container}" \
    --volume "${script_dir}/fixtures/backup-before-pre-upgrade.sh:/old-backup.sh:ro" \
    --env "DATABASE_URL=${tls_connection}" --env BACKUP_CHECK_SUBSET=100% "$@" \
    --entrypoint sh "${image}" /old-backup.sh 2>&1
}
fail() { echo "recovery point test: $1" >&2; exit 1; }
succeeds() {
  output="$("$@")" || { printf '%s\n' "$output" >&2; fail "backup failed: $*"; }
  printf '%s\n' "$output" | grep -Fx 'backup stage=complete status=success' >/dev/null
  if printf '%s\n' "$output" | grep -F 'disposable-' >/dev/null; then fail 'secret in output'; fi
}
fails_at() {
  expected_stage="$1"
  shift
  if output="$("$@")"; then fail "backup succeeded: $*"; fi
  printf '%s\n' "$output" | grep -E "^backup stage=${expected_stage} status=failed " >/dev/null \
    || { printf '%s\n' "$output" >&2; fail "did not fail at ${expected_stage}"; }
  if printf '%s\n' "$output" | grep -F 'status=success' >/dev/null; then fail 'false success'; fi
}
database() {
  engine exec "${database_container}" psql -At -v ON_ERROR_STOP=1 -U knowledge_vault \
    -d "${2:-knowledge_vault}" -c "$1"
}
state() { database "UPDATE backup_probe SET marker = '$1' WHERE id = 1" >/dev/null; }
heartbeat() { database "SELECT succeeded_at FROM operational_heartbeats WHERE name = 'backup'"; }
ids() {
  repo_restic snapshots --tag "$1" --json | grep -o '"id":"[0-9a-f]*"' | cut -d'"' -f4 || true
}
count() { ids "$1" | grep -c . || true; }
regular=knowledge-vault-postgresql
protected=knowledge-vault-preupgrade
# added TAG BEFORE: the snapshot of TAG that is not in the BEFORE list. `--latest` cannot be used:
# restic applies it per path, and every run dumps into a new directory.
added() {
  new="$(ids "$1" | grep -vxF "$2")"
  [ "$(printf '%s\n' "$new" | grep -c .)" -eq 1 ] || fail "expected one new $1 snapshot"
  printf '%s\n' "$new"
}
# seed TAG AGE: a dump of the current state, recorded as if it had been taken AGE ago.
seed() {
  repo_run --read-only --tmpfs /tmp:rw,size=256m --network "container:${database_container}" \
    --env "DATABASE_URL=${tls_connection}" --env RESTIC_CACHE_DIR=/tmp/cache \
    --entrypoint sh "${image}" -ec '
      cd "$(mktemp -d)"
      pg_dump --dbname="$DATABASE_URL" --format=custom --file=knowledge-vault.dump
      restic backup knowledge-vault.dump --host knowledge-vault --tag "$1" \
        --time "$(date -d "$2 ago" "+%F %T")" --json | tail -1' sh "$1" "$2" \
    | grep -o '"snapshot_id":"[0-9a-f]*"' | cut -d'"' -f4
}
# restores SNAPSHOT MARKER: restore into an empty database and compare the content.
restores() {
  rm -rf "${recovery}/restore" 2>/dev/null || engine run --rm --user 0:0 \
    --volume "${recovery}:/recovery" --entrypoint rm "${image}" -rf /recovery/restore
  mkdir "${recovery}/restore"
  chmod 0777 "${recovery}/restore"
  repo_run --volume "${recovery}/restore:/restore" --entrypoint restic "${image}" \
    restore "$1" --target /restore >/dev/null
  database 'DROP DATABASE IF EXISTS recovery_check' postgres >/dev/null
  database 'CREATE DATABASE recovery_check' postgres >/dev/null
  engine run --rm --network "container:${database_container}" \
    --volume "${recovery}/restore:/restore:ro" --volume "${work_dir}/secrets:/secrets:ro" \
    --entrypoint pg_restore "${image}" --no-owner --no-privileges \
    --dbname="$(printf '%s' "${tls_connection}" | sed 's|/knowledge_vault?|/recovery_check?|')" \
    /restore/knowledge-vault.dump
  restored="$(database 'SELECT marker FROM backup_probe WHERE id = 1' recovery_check)"
  [ "${restored}" = "$2" ] || fail "snapshot restored '${restored}', expected '$2'"
}

repo_restic init >/dev/null

# Invalid settings stop before the database or the repository is touched.
for setting in BACKUP_CLASS=preupgrade BACKUP_PRE_UPGRADE_KEEP_HOURS=0 \
  BACKUP_PRE_UPGRADE_KEEP_HOURS=23 BACKUP_PRE_UPGRADE_KEEP_HOURS=337 \
  BACKUP_PRE_UPGRADE_KEEP_HOURS=072 BACKUP_PRE_UPGRADE_KEEP_HOURS=forever; do
  fails_at configuration job --env "${setting}"
done
test "$(repo_restic snapshots --json)" = '[]'

# H: a snapshot in the earlier format. F: pre-upgrade points on both sides of the 72 h window.
state legacy
legacy_id="$(seed "${regular}" '2 days')"
state aged
aged_id="$(seed "${protected}" '960 hours')"
seed "${protected}" '73 hours' >/dev/null
state young
young_id="$(seed "${protected}" '71 hours')"

state nightly
succeeds job
test "$(count "${protected}")" -eq 1
test "$(ids "${protected}")" = "${young_id}"
ids "${regular}" | grep -Fx "${legacy_id}" >/dev/null
restores "${legacy_id}" legacy
nightly_id="$(added "${regular}" "${legacy_id}")"

# B: the pre-upgrade run removes nothing and leaves the scheduled heartbeat alone.
state before-first-upgrade
regular_before="$(ids "${regular}")"
heartbeat_before="$(heartbeat)"
protected_before="$(ids "${protected}")"
succeeds job --env BACKUP_CLASS=pre-upgrade
first_id="$(added "${protected}" "${protected_before}")"
test "$(ids "${regular}")" = "${regular_before}"
test "$(count "${protected}")" -eq 2
test "$(heartbeat)" = "${heartbeat_before}"
ids "${regular}" | grep -Fx "${nightly_id}" >/dev/null

# D: a second deployment within the window keeps both points.
state damaged
succeeds job
state before-second-upgrade
protected_before="$(ids "${protected}")"
succeeds job --env BACKUP_CLASS=pre-upgrade
second_id="$(added "${protected}" "${protected_before}")"

# A, C: repeated runs under the strictest policy still leave one scheduled snapshot.
for marker in post-upgrade-1 post-upgrade-2 post-upgrade-3; do
  state "${marker}"
  succeeds job --env BACKUP_KEEP_DAILY=1 --env BACKUP_KEEP_WEEKLY=1 --env BACKUP_KEEP_MONTHLY=1
done
test "$(count "${regular}")" -eq 1
test "$(count "${protected}")" -eq 3
# E: the content of each pre-upgrade state is still recoverable after prune.
restores "${first_id}" before-first-upgrade
restores "${second_id}" before-second-upgrade
restores "$(ids "${regular}")" post-upgrade-3

# L: the previous image, as after a rollback, applies its own policy to scheduled snapshots only.
# It ignores BACKUP_CLASS and releases nothing, even a point older than the window.
seed "${protected}" '100 hours' >/dev/null
state rolled-back
succeeds old_job --env BACKUP_KEEP_DAILY=1 --env BACKUP_KEEP_WEEKLY=1 --env BACKUP_KEEP_MONTHLY=1
test "$(count "${regular}")" -eq 1
test "$(count "${protected}")" -eq 4
restores "${first_id}" before-first-upgrade

# I: a failed dump creates no point and releases nothing.
wrong_url="$(printf '%s' "${tls_connection}" | sed 's/disposable-database-password/wrong-password/')"
fails_at dump job --env BACKUP_CLASS=pre-upgrade --env "DATABASE_URL=${wrong_url}"
fails_at dump job --env "DATABASE_URL=${wrong_url}"
test "$(count "${protected}")" -eq 4

# J: a failed retention or release is a failed backup with no heartbeat.
inject() {
  job --volume "${recovery}/bin:/fault:ro" \
    --env PATH=/fault:/usr/local/bin:/usr/bin:/bin --env "FAIL_RESTIC=$1"
}
heartbeat_before="$(heartbeat)"
for fault in retention listing expiry; do
  fails_at retention inject "${fault}"
  test "$(heartbeat)" = "${heartbeat_before}"
done
test "$(count "${protected}")" -eq 4
# K: the next run completes what the failed one did not.
succeeds job
test "$(count "${protected}")" -eq 3
restores "${first_id}" before-first-upgrade

# K: another restic process, and then the lock it leaves when killed, block the exclusive lock
# that retention and verification need. Both classes fail visibly, the pre-upgrade run only after
# its snapshot is written, and a repeated run after unlocking succeeds.
holder="$(repo_run --detach --entrypoint sh "${image}" -c \
  '{ echo x; sleep 600; } | restic backup --stdin --tag interrupted')"
attempts=0
until [ "$(repo_restic list locks --no-lock | grep -c .)" -gt 0 ]; do
  attempts=$((attempts + 1))
  [ "${attempts}" -lt 30 ] || fail 'no lock appeared'
  sleep 1
done
fails_at retention job
engine kill "${holder}" >/dev/null
engine rm --force "${holder}" >/dev/null 2>&1 || true
fails_at retention job
fails_at verification job --env BACKUP_CLASS=pre-upgrade
test "$(count "${protected}")" -eq 4
repo_restic unlock --remove-all >/dev/null
succeeds job --env BACKUP_CLASS=pre-upgrade
succeeds job
test "$(count "${protected}")" -eq 5
restores "${first_id}" before-first-upgrade

# G: with no further deployment, the last point is released although it is alone under its tag.
# shellcheck disable=SC2046 # One argument per snapshot ID.
repo_restic forget $(ids "${protected}") >/dev/null
seed "${protected}" '960 hours' >/dev/null
succeeds job
test "$(count "${protected}")" -eq 0

# The window is configurable within its bounds.
seed "${protected}" '25 hours' >/dev/null
succeeds job
test "$(count "${protected}")" -eq 1
succeeds job --env BACKUP_PRE_UPGRADE_KEEP_HOURS=24
test "$(count "${protected}")" -eq 0

# J: repository damage is reported by verification, for both classes.
engine run --rm --user 0:0 --volume "${recovery}/repository:/repository" --entrypoint sh \
  "${image}" -ec '
    pack="$(find /repository/data -type f | head -1)"
    chmod u+w "$pack"
    printf damaged | dd of="$pack" bs=1 seek=40 conv=notrunc 2>/dev/null'
heartbeat_before="$(heartbeat)"
fails_at verification job --env BACKUP_CLASS=pre-upgrade
test "$(heartbeat)" = "${heartbeat_before}"

echo "pre-upgrade recovery point test passed"

echo "backup and restore smoke test passed"
