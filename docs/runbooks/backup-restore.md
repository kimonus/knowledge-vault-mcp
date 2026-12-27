# Backup, restore, and disaster recovery

For standalone Docker, use [encrypted backup and fresh-instance recovery](docker-standalone.md#encrypted-backup-and-fresh-instance-recovery).
It creates a separate target and new credentials, verifies the full repository and does not prune.
The Kubernetes/reference-deployment procedure below keeps its existing retention behavior.

The backup image runs `pg_dump --format=custom` into a temporary filesystem, sends it to an
encrypted restic repository, applies retention, and executes `restic check --read-data-subset`.
The Job runs with a read-only root filesystem; the dump and the restic cache live on its `/tmp`
volume. Every snapshot carries the tag `knowledge-vault-postgresql` and the host name
`knowledge-vault` (override with `BACKUP_HOST`), and retention is applied to that tag as one
group, so `keepDaily`/`keepWeekly`/`keepMonthly` bound the repository regardless of which Pod
produced a snapshot. Snapshots written by earlier versions under per-run paths carry the same tag
and are pruned by the same policy on the next run.
The chart is disabled by default and requires an existing Secret containing `database-url`,
`repository`, and `password`.

## Configure and verify backups

Use an off-cluster restic repository and an independently protected password/recovery record.
Initialize the repository once with the official restic client, create the Kubernetes Secret, set
`backup.enabled=true`, and inspect every CronJob result. At least monthly, run a full `restic check
--read-data`; the scheduled subset check is not a substitute for restore testing.

## Pre-upgrade recovery point

Before every production upgrade, take a snapshot that scheduled and manual retention cannot
displace. Run one backup Job from the CronJob with `BACKUP_CLASS=pre-upgrade`, using a backup image
that supports it:

```bash
kubectl -n NAMESPACE create job --from=cronjob/RELEASE-knowledge-vault-backup JOB \
    --dry-run=client -o yaml \
  | kubectl set env --local -f - BACKUP_CLASS=pre-upgrade -o yaml \
  | kubectl set image --local -f - backup=VERIFIED_BACKUP_IMAGE@sha256:DIGEST -o yaml \
  | kubectl -n NAMESPACE create -f -
kubectl -n NAMESPACE wait --for=condition=complete job/JOB --timeout=30m
kubectl -n NAMESPACE logs job/JOB
```

The log must contain both `backup class=pre-upgrade` and `backup stage=complete status=success`;
do not upgrade otherwise. **An earlier image ignores the setting and silently writes an ordinary
snapshot**, so on the first upgrade to this feature the image override above is required. Record
the snapshot ID from the `snapshot ID saved` line, restore-test that ID, and confirm it is listed by
`restic snapshots --tag knowledge-vault-preupgrade`. Delete the restored dump after the test; the
encrypted snapshot is the recovery point.

The first scheduled backup that finds it older than `backup.preUpgradeKeepHours` (72) removes it, so
it normally lives up to one day longer than the window. If backups are failing, it stays. Each
deployment has its own point; repeating an interrupted deployment adds one and keeps the earlier
ones. After an upgrade has changed or damaged data, do not take that second snapshot as a
substitute: use the ID recorded before the first attempt. To keep a point longer during an
incident, suspend the backup CronJob and resume it afterwards.

After a rollback to an image without this feature, the protected snapshots are neither pruned nor
expired. Remove one that is no longer needed with `restic forget --prune ID`.

## Disposable restore test

1. Create a new isolated PostgreSQL/pgvector database with no production network consumers.
2. List scheduled snapshots with `restic snapshots --tag knowledge-vault-postgresql` and pre-upgrade
   ones with `--tag knowledge-vault-preupgrade`, then restore a chosen ID to a temporary directory.
   Do not use `latest`: it spans both classes.
3. Verify the repository snapshot identity and dump with `pg_restore --list`.
4. Restore with `pg_restore --clean --if-exists --no-owner --no-privileges --dbname=DISPOSABLE_URL`.
5. Run `alembic current`, start an API against the disposable DB, authenticate with disposable
   credentials, and verify representative search/fetch/correction behavior and row counts.
6. Destroy only the explicitly named disposable database and temporary restore directory.

Record restore duration, snapshot ID, migration revision, and checks performed—never assertion
content. A backup is not considered usable until this exercise succeeds.

## Disaster recovery

Stop writers, preserve the failed database volume for forensics, provision a clean compatible
PostgreSQL/pgvector instance, restore the newest verified snapshot (after a damaging upgrade, the
pre-upgrade snapshot recorded before it), apply only reviewed forward
migrations, rotate DB/tunnel/bearer credentials, then restore API and worker service. Validate
health, queue depth, known assertion IDs, and deletion audit continuity before reopening access.

Hard-deleted data remains in backups taken before the deletion until retention removes those
snapshots—up to the longest configured period (six months with the default `keepMonthly`), and for
a pre-upgrade snapshot until it is released as described above.
Restrict restores, and when a deletion must take effect sooner, shorten the policy or remove the
affected snapshots with `restic forget --prune`.

Retention and `restic check` need an exclusive repository lock. A backup Job that was killed can
leave a lock behind, and later runs, including pre-upgrade ones, then fail with
`repository is already locked`. Confirm that no backup is running, then run
`restic unlock --remove-all` and repeat.

A successful scheduled run records a `backup` heartbeat in the database; the
[watchdog](monitoring.md) reports when it goes stale.

To keep the repository on a directory of the node—an external drive, for instance—set
`backup.repositoryHostPath` and, if the directory belongs to another user, `backup.runAsUser` and
`backup.runAsGroup`. The Job then fails to start when the directory is missing rather than
writing somewhere else. A drive in the same machine protects against a failed disk or a bad
deploy, not against losing the machine; keep the repository password somewhere that survives the
loss of the disk holding the database.

The Job's NetworkPolicy allows egress to the repository through `networkPolicy.backupEgress`
(TCP 443 by default); adjust it for SFTP, a LAN target, or another port.
