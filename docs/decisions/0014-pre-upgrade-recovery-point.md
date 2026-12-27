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

- `BACKUP_CLASS=pre-upgrade` writes a snapshot tagged only `knowledge-vault-preupgrade`, in the same
  repository. The tag is set by `restic backup`, so there is no moment without protection. That run
  removes nothing and does not refresh the backup heartbeat.
- Scheduled runs keep their existing policy, then forget by ID, and prune, the pre-upgrade
  snapshots older than `preUpgradeKeepHours` by the clock.
- The window defaults to 72 hours, so a deployment late on a Friday is still covered on Monday.
  It is configurable from 24 to 336 hours; there is no unlimited setting.

## Consequences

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

- `--keep-within` on all snapshots: keeps every scheduled and manual run of the window, is anchored
  to the newest snapshot, and an earlier image would drop the protection after a rollback.
- A second tag alongside the common one: the earlier image would still match and prune it.
- A second repository: more secrets, initialization and checks for no gain against this failure.
- A Helm pre-upgrade hook: would run a backup on every `helm upgrade`, including values-only ones,
  and couple rollback and hook failures to repository availability. The step stays explicit.
