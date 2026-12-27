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
pre_upgrade_keep_hours="${BACKUP_PRE_UPGRADE_KEEP_HOURS:-72}"
case "${backup_class}" in
  scheduled) snapshot_tag="${backup_tag}" ;;
  pre-upgrade) snapshot_tag="${pre_upgrade_tag}" ;;
  *) echo "BACKUP_CLASS must be scheduled or pre-upgrade" >&2; exit 2 ;;
esac
case "${pre_upgrade_keep_hours}" in
  '' | 0* | *[!0-9]* | ????*) keep_hours_valid=false ;;
  *) keep_hours_valid=true ;;
esac
if [ "${keep_hours_valid}" != true ] || [ "${pre_upgrade_keep_hours}" -lt 24 ] \
  || [ "${pre_upgrade_keep_hours}" -gt 336 ]; then
  echo "BACKUP_PRE_UPGRADE_KEEP_HOURS must be an integer from 24 to 336" >&2
  exit 2
fi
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

# Release pre-upgrade snapshots by their age against the clock. restic's --keep-within counts
# from the newest snapshot of a group, so it would keep the last one of this tag forever.
expire_pre_upgrade_snapshots() {
  listing="$(restic snapshots --tag "${pre_upgrade_tag}" --json)"
  entries="$(printf '%s' "${listing}" | perl -MJSON::PP -0777 -e \
    'print "$_->{id} $_->{time}\n" for @{ decode_json(<STDIN>) // [] }')"
  cutoff=$(($(date +%s) - pre_upgrade_keep_hours * 3600))
  expired=
  while read -r id time; do
    [ -n "${id}" ] || continue
    created="$(date -d "${time}" +%s)"
    if [ "${created}" -lt "${cutoff}" ]; then
      expired="${expired} ${id}"
    fi
  done <<ENTRIES
${entries}
ENTRIES
  if [ -n "${expired}" ]; then
    # shellcheck disable=SC2086 # One argument per snapshot ID.
    restic forget --prune ${expired}
  fi
}

begin dump
pg_dump --dbname="${DATABASE_URL}" --format=custom --no-owner --no-privileges --file="${dump_path}"
begin snapshot
(
  cd "${backup_dir}"
  restic backup knowledge-vault.dump --host "${backup_host}" --tag "${snapshot_tag}"
)
# A pre-upgrade run removes nothing: the database it precedes is about to change, and an older
# scheduled snapshot may still be needed.
if [ "${backup_class}" = scheduled ]; then
  begin retention
  restic forget --tag "${backup_tag}" --group-by tags \
    --keep-daily "${BACKUP_KEEP_DAILY:-7}" \
    --keep-weekly "${BACKUP_KEEP_WEEKLY:-4}" \
    --keep-monthly "${BACKUP_KEEP_MONTHLY:-6}" --prune
  expire_pre_upgrade_snapshots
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
