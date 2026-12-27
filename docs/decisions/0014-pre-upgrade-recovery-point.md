# ADR 0014: A separately tagged, time-bounded pre-upgrade snapshot

## Context

The Kubernetes backup job applies `keep-daily`/`keep-weekly`/`keep-monthly` to one tag, so a
post-upgrade run replaces the same day's pre-upgrade snapshot (#221). After a damaging migration
the later run records the damaged state and removes the point needed to recover from it.

Verified with restic 0.19.1:

- `--keep-within` counts from the newest snapshot of a group, not from the current time. A lone
  snapshot in its own group is therefore kept forever.
- `--keep-tag` has no expiry.
- Repeating `--tag` selects either tag into the same policy run, mixing the two classes.

## Decision

- One installation uses one restic repository. Ordinary retention groups by tag alone, so a second
  installation in the same repository already displaces the first one's scheduled snapshots.
  Sharing a repository is unsupported.
- `BACKUP_CLASS=pre-upgrade` writes a snapshot tagged `knowledge-vault-preupgrade` and
  `knowledge-vault-owner-SYSTEM_IDENTIFIER-DATABASE_OID`, both set by the one `restic backup`, so
  there is no moment without protection. That run removes nothing and does not refresh the backup
  heartbeat.
- The window is a fixed 72 hours by the clock, so a deployment late on a Friday is still covered on
  Monday. There is no setting: one applied at cleanup time could shorten a guarantee already given.
- Scheduled runs keep their existing policy, then forget by ID, and prune, the expired pre-upgrade
  snapshots of their own database. The listing is validated and the whole release decided before
  anything is removed; anything unexpected fails the run. Expired snapshots of another owner are
  left and counted in a warning.

## Consequences

- The owner comes from the database, not from `BACKUP_HOST`, which is the same by default in every
  installation. It survives restarts, upgrades and rollbacks of the same cluster and database. It
  changes when the data is restored into a new cluster or database (disaster recovery,
  `pg_upgrade` by dump): points taken before that are no longer released automatically and must be
  removed by hand. Normal operation accumulates nothing.
- A copy of the same database cluster made at block level keeps the identity and counts as the same
  owner. It still cannot release a point before 72 hours.
- Scheduled runs need `pg_control_system()`, which PostgreSQL grants to every role, but only when
  a pre-upgrade snapshot exists.
- While the listing cannot be validated, scheduled retention is not applied and the run fails.
- Earlier images filter on `knowledge-vault-postgresql`, so after a rollback they cannot remove a
  pre-upgrade snapshot. They also cannot release one: it stays until a scheduled run of a newer
  image, or manual removal. They ignore `BACKUP_CLASS` and write an ordinary snapshot.
- Release happens only when a scheduled backup succeeds up to retention, so the effective lifetime
  is the window plus up to one schedule interval, or longer while backups fail.
- Every deployment adds a point; each expires on its own. Deduplication makes the extra disk use
  roughly the data that changed between snapshots.
- A hard deletion can persist in a pre-upgrade snapshot for that lifetime, which matters only where
  the ordinary policy is shorter.
- The protection is against this project's retention, not against someone holding the repository
  credentials.

## Alternatives rejected

- A configurable window: the cleanup run's value would apply to earlier points. Recording a
  deadline per snapshot would fix that at the cost of another format to validate.
- Ownership by `BACKUP_HOST`: identical by default. An operator-chosen ID: one more setting that
  is silently wrong when copied.
- A dedicated repository alone, without an owner tag: a misconfigured second installation would
  remove the first one's expired points.
- `--keep-within` on all snapshots: keeps every scheduled and manual run of the window, is anchored
  to the newest snapshot, and an earlier image would drop the protection after a rollback.
- A second tag alongside the common one: the earlier image would still match and prune it.
- A second repository: more secrets, initialization and checks for no gain against this failure.
- A Helm pre-upgrade hook: would run a backup on every `helm upgrade`, including values-only ones,
  and couple rollback and hook failures to repository availability. The step stays explicit.
