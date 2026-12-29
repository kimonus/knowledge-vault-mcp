#!/bin/sh
set -eu

stage=configuration
backup_dir=
finish() {
  rc=$?
  trap - EXIT
  if [ "$rc" -ne 0 ]; then
    printf 'backup stage=%s status=failed exit_code=%s\n' "$stage" "$rc" >&2
  fi
  if [ -n "$backup_dir" ]; then
    if ! rm -rf "$backup_dir"; then
      printf 'backup stage=cleanup status=warning\n' >&2
    fi
  fi
  exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
begin() {
  stage=$1
  printf 'backup stage=%s status=started\n' "$stage" >&2
}
begin configuration

: "${DATABASE_URL:?DATABASE_URL must be supplied by Secret}"
: "${RESTIC_REPOSITORY:?RESTIC_REPOSITORY must be supplied by Secret}"
: "${RESTIC_PASSWORD_FILE:?RESTIC_PASSWORD_FILE must point to a mounted Secret file}"

backup_tag="knowledge-vault-postgresql"
# A pre-upgrade snapshot carries only this tag. The scheduled retention below, including the one
# in every earlier image a rollback may run, filters on the tag above and therefore never sees it.
pre_upgrade_tag="knowledge-vault-preupgrade"
backup_class="${BACKUP_CLASS:-scheduled}"
# The guarantee is fixed: a setting that could shorten it would apply to points already taken.
pre_upgrade_keep_hours=72
case "${backup_class}" in
  scheduled) snapshot_tag="${backup_tag}" ;;
  pre-upgrade) snapshot_tag="${pre_upgrade_tag}" ;;
  *) echo "BACKUP_CLASS must be scheduled or pre-upgrade" >&2; exit 2 ;;
esac
printf 'backup class=%s\n' "${backup_class}" >&2

begin scratch
backup_dir="$(mktemp -d)"
dump_path="${backup_dir}/knowledge-vault.dump"

# The container root filesystem is read-only; keep the restic cache on the writable scratch volume.
RESTIC_CACHE_DIR="${RESTIC_CACHE_DIR:-${backup_dir}/restic-cache}"
export RESTIC_CACHE_DIR

# Snapshots are identified by a stable host and tag. The dump directory and the Pod hostname differ
# on every run, so retention must not group by path or by the container hostname.
backup_host="${BACKUP_HOST:-knowledge-vault}"

# A pre-upgrade snapshot belongs to the database it was taken from. The cluster's system identifier
# and the database OID tell installations apart even when they share BACKUP_HOST.
owner_tag() {
  identity="$(psql --dbname="${DATABASE_URL}" --no-psqlrc --tuples-only --no-align \
    --set=ON_ERROR_STOP=1 --command="SELECT c.system_identifier || '-' || d.oid
      FROM pg_control_system() AS c, pg_database AS d WHERE d.datname = current_database()")"
  case "${identity}" in
    '' | *[!0-9-]*) echo "database identity is not readable" >&2; return 1 ;;
  esac
  printf 'knowledge-vault-owner-%s' "${identity}"
}

# Decide what to release before anything is removed. The age is measured against the clock:
# restic's --keep-within counts from the newest snapshot of a group and never releases the last one.
# A listing that is not exactly what is expected fails the run.
plan_pre_upgrade_release() {
  expired=
  listing="$(restic snapshots --tag "${pre_upgrade_tag}" --json)"
  entries="$(printf '%s' "${listing}" | PRE_UPGRADE_TAG="${pre_upgrade_tag}" \
    perl -MJSON::PP -0777 -e '
      my $list = JSON::PP->new->allow_nonref->decode(scalar <STDIN>);
      die "snapshot listing is not an array\n" unless ref $list eq "ARRAY";
      for my $s (@$list) {
        die "snapshot entry is not an object\n" unless ref $s eq "HASH";
        my ($id, $time, $tags) = @$s{qw(id time tags)};
        die "snapshot entry has no full ID\n"
          unless defined $id && !ref $id && $id =~ /\A[0-9a-f]{64}\z/;
        die "snapshot entry has no timestamp\n"
          unless defined $time && !ref $time
          && $time =~ /\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)\z/;
        die "snapshot entry lacks the pre-upgrade tag\n"
          unless ref $tags eq "ARRAY" && grep { defined && $_ eq $ENV{PRE_UPGRADE_TAG} } @$tags;
        my ($owner) = grep { defined && /\Aknowledge-vault-owner-[0-9-]+\z/ } @$tags;
        print "$id $time ", $owner // "none", "\n";
      }')"
  [ -n "${entries}" ] || return 0
  owner="$(owner_tag)"
  cutoff=$(($(date +%s) - pre_upgrade_keep_hours * 3600))
  foreign=0
  while read -r id time snapshot_owner; do
    created="$(date -d "${time}" +%s)"
    [ "${created}" -lt "${cutoff}" ] || continue
    if [ "${snapshot_owner}" = "${owner}" ]; then
      expired="${expired} ${id}"
    else
      foreign=$((foreign + 1))
    fi
  done <<ENTRIES
${entries}
ENTRIES
  if [ "${foreign}" -gt 0 ]; then
    printf 'backup stage=retention status=warning expired_foreign_pre_upgrade=%s\n' "${foreign}" >&2
  fi
}

# A client message can quote any part of a malformed connection string, the password included, so
# none is copied into the log. Only the fixed reasons below are.
unready_reason() {
  case "$1" in
    1 | 2) ;;
    3) echo invalid_connection_settings; return 0 ;;
    *) echo probe_failed; return 0 ;;
  esac
  # pg_isready does not say why. One real connection does.
  message="$(PGCONNECT_TIMEOUT=2 LC_ALL=C psql --dbname="${DATABASE_URL}" --no-psqlrc \
    --command='SELECT 1' 2>&1 >/dev/null || true)"
  case "${message}" in
    *'could not translate host name'*) echo name_resolution ;;
    *'Connection refused'*) echo connection_refused ;;
    *'timeout expired'*) echo timeout ;;
    *'No route to host'* | *'Network is unreachable'*) echo network_unreachable ;;
    *'the database system is'*) echo database_not_accepting ;;
    *) echo other ;;
  esac
}

# A network policy may admit a new Pod only after its first connection attempt, so wait for the
# database for a bounded time instead of spending one of the Job's retries. Only "rejecting" (1) and
# "no response" (2) can pass with time; anything else is reported at once. The last attempt may end
# a few seconds after the 30 second limit.
begin database
database_attempts=1
database_deadline=$(($(date +%s) + 30))
while :; do
  ready=0
  pg_isready --dbname="${DATABASE_URL}" --timeout=2 --quiet 2>/dev/null || ready=$?
  [ "${ready}" -ne 0 ] || break
  if { [ "${ready}" -ne 1 ] && [ "${ready}" -ne 2 ]; } || [ "$(date +%s)" -ge "${database_deadline}" ]; then
    printf 'backup database attempts=%s ready=no reason=%s\n' \
      "${database_attempts}" "$(unready_reason "${ready}")" >&2
    exit "${ready}"
  fi
  sleep 1
  database_attempts=$((database_attempts + 1))
done
printf 'backup database attempts=%s ready=yes\n' "${database_attempts}" >&2
begin dump
pg_dump --dbname="${DATABASE_URL}" --format=custom --no-owner --no-privileges --file="${dump_path}"
begin snapshot
# One restic call sets every tag, so the snapshot never exists without them.
set -- --tag "${snapshot_tag}"
if [ "${backup_class}" = pre-upgrade ]; then
  owner="$(owner_tag)"
  set -- "$@" --tag "${owner}"
fi
(
  cd "${backup_dir}"
  restic backup knowledge-vault.dump --host "${backup_host}" "$@"
)
# A pre-upgrade run removes nothing: the database it precedes is about to change, and an older
# scheduled snapshot may still be needed.
if [ "${backup_class}" = scheduled ]; then
  begin retention
  plan_pre_upgrade_release
  restic forget --tag "${backup_tag}" --group-by tags \
    --keep-daily "${BACKUP_KEEP_DAILY:-7}" \
    --keep-weekly "${BACKUP_KEEP_WEEKLY:-4}" \
    --keep-monthly "${BACKUP_KEEP_MONTHLY:-6}" --prune
  if [ -n "${expired}" ]; then
    # shellcheck disable=SC2086 # One argument per snapshot ID.
    restic forget --prune ${expired}
  fi
fi
begin verification
restic check --read-data-subset="${BACKUP_CHECK_SUBSET:-5%}"

# Record the success so the watchdog and the statistics tool can tell when backups stop. A
# database that predates the heartbeat table still gets its backup; only the record is skipped.
# The heartbeat reports the scheduled backup, so a manual pre-upgrade run does not refresh it.
if [ "${backup_class}" = scheduled ]; then
  begin heartbeat
  psql --dbname="${DATABASE_URL}" --quiet --no-psqlrc --set=ON_ERROR_STOP=1 --command="
    INSERT INTO operational_heartbeats (name, succeeded_at) VALUES ('backup', now())
    ON CONFLICT (name) DO UPDATE SET succeeded_at = EXCLUDED.succeeded_at, detail = NULL" \
    || printf 'backup stage=heartbeat status=warning\n' >&2
fi
printf 'backup stage=complete status=success\n' >&2
