# Backup, restore, and disaster recovery

For standalone Docker, use [encrypted backup and fresh-instance recovery](docker-standalone.md#encrypted-backup-and-fresh-instance-recovery).
It creates a separate target and new credentials, verifies the full repository and does not prune.
The Kubernetes/reference-deployment procedure below keeps its existing retention behavior.

The backup image first waits about 30 seconds for the database to accept connections (a network
policy may admit a new Pod only shortly after it starts) and logs the number of attempts; a database
that stays unreachable fails the run at `stage=database` with `ready=no reason=...`:
`name_resolution`, `connection_refused`, `timeout`, `network_unreachable`,
`database_not_accepting`, `invalid_connection_settings`, `probe_failed` or `other`. Client error
messages are not logged, because they can quote a malformed `DATABASE_URL`, including its password.
An unencoded `@` in the password shows up as `name_resolution`. It then runs `pg_dump --format=custom` into a temporary filesystem, sends it to an
encrypted restic repository, applies retention, and executes `restic check --read-data-subset`.
The Job runs with a read-only root filesystem; the dump and the restic cache live on its `/tmp`
volume. Every scheduled snapshot carries the tag `knowledge-vault-postgresql` (pre-upgrade ones
carry [other tags](#pre-upgrade-recovery-point)) and the host name `knowledge-vault` (override with
`BACKUP_HOST`), and retention is applied to that tag as one group, so `keepDaily`/`keepWeekly`/`keepMonthly` bound the repository regardless of which Pod
produced a snapshot. Snapshots written by earlier versions under per-run paths carry the same tag
and are pruned by the same policy on the next run.
The chart is disabled by default and requires an existing Secret containing `database-url`,
`repository`, and `password`.

## Configure and verify backups

Give each installation its own repository: retention would otherwise remove another installation's
snapshots. Use an off-cluster restic repository and an independently protected password/recovery record.
Initialize the repository once with the official restic client, create the Kubernetes Secret, set
`backup.enabled=true`, and inspect every CronJob result. At least monthly, run a full `restic check
--read-data`; the scheduled subset check is not a substitute for restore testing.

## Pre-upgrade recovery point

Before every production upgrade, take a snapshot that scheduled and manual retention cannot
displace. It is guaranteed for 72 hours. Run one backup Job from the CronJob with
`BACKUP_CLASS=pre-upgrade`, using a backup image that supports it:

```bash
kubectl -n NAMESPACE create job --from=cronjob/RELEASE-knowledge-vault-backup JOB \
    --dry-run=client -o yaml \
  | kubectl set env --local -f - BACKUP_CLASS=pre-upgrade -o yaml \
  | kubectl set image --local -f - backup=VERIFIED_BACKUP_IMAGE@sha256:DIGEST -o yaml \
  | kubectl -n NAMESPACE create -f -
kubectl -n NAMESPACE wait --for=condition=complete job/JOB --timeout=30m
kubectl -n NAMESPACE logs job/JOB
```

Do not upgrade unless all of these hold:

1. The Job completed, and its log contains both `backup class=pre-upgrade` and
   `backup stage=complete status=success`. A failed Job is not accepted even if it saved a snapshot.
2. You recorded the ID from the `snapshot ID saved` line.
3. `restic snapshots --tag knowledge-vault-preupgrade` lists that ID.
4. A restore test of that ID succeeded. Delete the restored dump afterwards; the encrypted snapshot
   is the recovery point.

**An earlier image ignores `BACKUP_CLASS` and silently writes an ordinary snapshot**, so on the
first upgrade to this feature the image override above is required.

The snapshot also carries `knowledge-vault-owner-…`, which identifies the database it came from.
The first scheduled backup of that database that finds it older than 72 hours removes it, so it
normally lives up to one day longer. If backups are failing, it stays. Each deployment has its own
point; repeating an interrupted deployment adds one and keeps the earlier ones. After an upgrade
has changed or damaged data, do not take another snapshot as a substitute: use the ID recorded
before the first attempt. To keep a point longer during an incident, suspend the backup CronJob and
resume it afterwards.

### Snapshots that are not released automatically

Remove these by hand once they are older than 72 hours and no recovery needs them:

- after a rollback to an image without this feature, which neither prunes nor expires them, for as
  long as the rollback lasts;
- after the data moved into a new PostgreSQL cluster or database, because the old owner no longer
  runs. Scheduled backups then report `status=warning expired_foreign_pre_upgrade=N`.

```bash
restic snapshots --tag knowledge-vault-preupgrade   # check each time and owner tag
restic forget --prune SNAPSHOT_ID
```

## Stale repository locks

A lock usually has a living owner: a backup Job, a `restore`, `check`, `forget` or `prune` from an
operator shell, or another client of the repository. Removing its lock lets a second writer work
against it and can damage the repository.

1. Stop new work: suspend the backup CronJob. Suspending does not stop Jobs that already run.
2. List Jobs and wait for every backup Job to finish, including manually created ones, or stop one
   deliberately. Stop or wait for every manual restic command and every other client, on all hosts.
3. Inspect what is left, and match its host name, PID and time to a process that is gone:

   ```bash
   restic list locks --no-lock
   restic cat lock LOCK_ID --no-lock
   ```

4. Run `restic unlock`. It removes only locks restic considers stale and leaves a live one alone.
   A fresh orphan is not yet stale: waiting about 30 minutes and repeating this is safest.
5. Only if a lock remains, you have confirmed independently that its owner no longer exists, and no
   other client can reach the repository meanwhile, run `restic unlock --remove-all`. This removes
   **every** lock, live ones included. Never automate it.
6. Run `restic check`, resume the CronJob and repeat the failed backup.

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
`repository is already locked`. See [Stale repository locks](#stale-repository-locks).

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
