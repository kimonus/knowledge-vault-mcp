# ADR 0016: The database states which older applications may run on it

## Context

An application rollback that keeps a newer schema hung: the init container waited for
`alembic current` to print `(head)`, which an image never prints for a revision it does not ship,
and `alembic upgrade head` in the migration Job failed the same way (#234). An old image cannot
know anything about a later revision.

## Decision

- Migration `0009_schema_compatibility` creates `schema_compatibility(revision,
  oldest_compatible_revision)`. Every revision from 0009 on declares
  `OLDEST_COMPATIBLE_REVISION`, inserts its row in `upgrade()` and deletes it in `downgrade()`.
  The value is the oldest schema head whose application may read **and write** on this schema.
- The floor never decreases along the chain. A repository test enforces this and that each floor
  is the revision itself or an ancestor.
- `knowledge-vault-schema wait` (init containers) and `migrate` (migration Job) share one rule:
  own head starts; an older database waits or is upgraded; an unknown revision is accepted only
  if its row names a floor the image ships, and is otherwise refused at once. No row means no.
- The chart uses the old loop and `alembic upgrade head` only when the image has no such command.
  The command's refusal never leads to them.
- A claimed floor is tested. `tests/fixtures/schema_images.json` maps every revision from a floor
  up to the previous head to a commit on `main` with that head. CI builds each image from its
  commit and runs it (API and worker) against the current head schema. No image with head 0008
  was published, so images are built, not pulled; no release or tag is created.
- The required `kubernetes` check rehearses the rollback through the chart, on every `main` run
  and on pull requests that change the chart, migrations, Dockerfile, the command or the
  rehearsal itself.

## Consequences

- Rollback across a later migration works only to builds that contain the command, and only when
  that migration's floor allows it.
- The first build with 0009 itself crosses a migration that older images cannot accept. The way
  back is a downgrade to the target image's head, run from the newer image, or the pre-upgrade
  recovery point. See [the migration runbook](../runbooks/migrations.md#rollback).
- A migration that forgets its declaration makes older images refuse the database.
- The standalone schema guard still requires the exact head (#241); see the proposed
  [amendment](#amendment-for-standalone-deployments-241).

## Alternatives

- A list in chart values: a stored release cannot know later revisions.
- Accepting every unknown revision: starts old writers on contracted schemas.
- A comment on `alembic_version`: needs the same migration and is harder to constrain and test.

## Amendment for standalone deployments (#241)

Status: proposed. No code implements this section yet.

### Behaviour today

- `SchemaGuard` is ready only at the exact head the image ships. Otherwise the API answers 503 and
  the worker pauses.
- `knowledge-vault-migrate` runs `alembic upgrade head`, which fails on a revision the image does
  not ship.
- The controller's `upgrade` accepts any pinned image and does not compare it with the database.
  Given an older image on a newer schema, the migration fails after the journal already says it may
  have begun. `recover` then asks for a restore into a new instance, although nothing changed.
- `restore` does not migrate, so it succeeds only for a dump at the image's own head.

### Decision

**One rule.** `classify` and `check` from `knowledge-vault-schema` serve every standalone caller.
A database is runnable when it is at the image's head, or ahead of it with a recorded floor that
the image ships.

**Schema guard: honours the record.** It reads the record only when the database revision is not
one the image ships, in the same session and under the same time limit. It still caches no positive
result. An ordinary check stays a single query.

**Standalone migration command: honours the record.** Under its advisory lock it classifies first.
An older database is upgraded and verified as today. A current or compatible newer one succeeds
without running Alembic. An incompatible one fails and names both revisions.

**Controller: asks the image, and does not read the record itself.**

- A read-only `knowledge-vault-schema check` exits 0 when the image runs on the database as it
  is, 3 when it would have to upgrade it first, and 1 when it cannot run or cannot read it.
- `upgrade` runs it in the candidate image before stopping any writer. A refusal leaves the
  instance as it was.
- For a candidate without `check`, the controller runs `alembic current` in it, and refuses when
  that fails. Such a build has the exact-head guard, so it must at least know the revision. The
  operation then counts as one that migrates.
- Rolling back is `upgrade` with the older image, with the same backup first. No new command.
- Relaxing `recover`, so that a failed operation without a migration returns to the previous image
  on the same database. The relaxation waits for the owner's decision and is not to be implemented
  before it. Its conditions:
  1. It returns only up to the point where forward-only is recorded today, before the gateway is
     opened. From that point on nothing changes. Today the point is the `migration_completed`
     marker, written after the migration step and before the API and worker start; an operation
     without a migration has the same boundary at the same place.
  2. The journal marks an operation as "no migration" only after exit 0 from `check` of the
     candidate image, before writers are stopped. Such an operation does not run the migration
     command, and the check that requires a completed migration before the gateway opens accepts
     the marker instead.
  3. The journal records the database revision. Before returning, `recover` reads it again, and
     stays forward-only if it differs or cannot be read.
  4. An operation with a candidate that has no `check` is always forward-only.

  Returning is safe only because the schema did not change and the floor states that the older
  application's writes are valid on it. It also covers an upgrade that changes no schema.

**Restore** follows the guard: a dump from a newer schema is accepted by an older image its record
allows. A dump older than the image is still refused.

### Fail-closed behaviour

Not ready, and no writes, when: the revision is unknown and has no row; the row names a floor the
image does not ship; `alembic_version` is missing, empty or has several rows; the image does not
ship exactly one head; a query fails or times out. The record is trusted as much as
`alembic_version`: whoever can write one can write the other.

### Rolling back from 0010

0010 declares the floor `0009_schema_compatibility`.

- **Kubernetes:** a build with head 0009 runs on 0010. CI runs one against the head schema.
- **Standalone:** this amendment changes nothing here. Every build made before it, whether its
  head is 0009 or 0010, keeps the exact-head guard and cannot be taught the record. Going from 0010
  back to a build with head 0009 still needs either the downgrade, run from the newer image, or a
  restore of the pre-upgrade snapshot into a new instance, which loses later writes.
- The downgrade drops `ix_assertions_embedding_model` and the 0010 row and changes no data. The
  controller has no command for it, [the migration runbook](../runbooks/migrations.md) gives no
  standalone steps, and it has not been run against a standalone instance.
- Proposed: the implementation documents those steps and rehearses them once in CI. The controller
  gets no general downgrade command, because other downgrades destroy data.

The first rollback that keeps a standalone schema will be across a later migration, to a build
that contains this amendment.

### Verification the implementation needs

- The guard and the migration command against a real database for every state above.
- The controller: refusal before writers stop, rollback, and recovery of a failed rollback.
- One engine run that upgrades across a compatible migration and rolls back.

### Rejected

- The controller reading the record: a second implementation of the rule, outside the image.
- A separate `rollback` command: it would repeat `upgrade` step for step.
- Accepting any newer revision: the same reason as above.
