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
- Standalone deployments apply the same rule (#241): see
  [the amendment](#amendment-for-standalone-deployments-241).

## Alternatives

- A list in chart values: a stored release cannot know later revisions.
- Accepting every unknown revision: starts old writers on contracted schemas.
- A comment on `alembic_version`: needs the same migration and is harder to constrain and test.

## Amendment for standalone deployments (#241)

Status: accepted.

### Behaviour before

- `SchemaGuard` was ready only at the exact head the image ships. Otherwise the API answered 503
  and the worker paused.
- `knowledge-vault-migrate` ran `alembic upgrade head`, which fails on a revision the image does
  not ship.
- The controller's `upgrade` accepted any pinned image without comparing it with the database.
  Given an older image on a newer schema, the migration failed after the journal already said it
  might have begun, and `recover` asked for a restore into a new instance although nothing had
  changed.
- `restore` does not migrate, so it succeeded only for a dump at the image's own head.

### Decision

**One rule.** `classify` and `check` from `knowledge-vault-schema` serve every standalone caller.
A database is runnable when it is at the image's head, or ahead of it with a recorded floor that
the image ships.

**Schema guard: honours the record.** It reads the record only when the database revision is not
one the image ships, in the same session and under the same time limit. It still caches no positive
result. An ordinary check stays a single query.

**Standalone migration command: honours the record.** Under its advisory lock it classifies first.
An older database is upgraded and verified. A current or compatible newer one succeeds without
running Alembic. An incompatible one fails and names both revisions.

**Controller: asks the image, and does not read the record itself.**

- A read-only `knowledge-vault-schema check` exits 0 when the image runs on the database as it
  is, 3 when it would have to upgrade it first, and 1 when it cannot run or cannot read it.
- `upgrade` runs it in the candidate image before journaling anything or stopping any writer. A
  refusal leaves the instance as it was. The database service has to be running.
- The probe prints that status, or `none` for a build without the command, and itself succeeds.
  Any other outcome is a refusal, however the engine adapter reports failures.
- For a candidate without `check`, the controller runs `alembic current` in it, and refuses when
  that fails. Such a build has the exact-head guard, so it must at least know the revision.
- Rolling back is `upgrade` with the older image, with the same backup first. No new command.
- `recover` is unchanged and treats a rollback as any upgrade: once the migration step has started
  it continues forward, or asks for a restore into a new instance when success was never recorded,
  even if the step would have changed nothing.

**Restore** follows the guard: a dump from a newer schema is accepted by an older image its record
allows. A dump older than the image is still refused.

### Fail-closed behaviour

Not ready, and no writes, when: the revision is unknown and has no row; the row names a floor the
image does not ship; `alembic_version` is missing, empty or has several rows; the image does not
ship exactly one head; a query fails or times out. The migration command upgrades a database with
a missing or empty `alembic_version`, as it must for a new instance, and refuses the other states.
The record is trusted as much as `alembic_version`: whoever can write one can write the other.

### Rolling back from 0010

0010 declares the floor `0009_schema_compatibility`.

- **Kubernetes:** a build with head 0009 runs on 0010. CI runs one against the head schema.
- **Standalone:** every build made before this amendment, whether its head is 0009 or 0010, keeps
  the exact-head guard and cannot be taught the record. Going from 0010 back to a build with head
  0009 needs the downgrade, run from the newer image, or a restore of the pre-upgrade snapshot
  into a new instance, which loses later writes. The downgrade drops
  `ix_assertions_embedding_model` and the 0010 row and changes no data.
  [The migration runbook](../runbooks/migrations.md#standalone-going-back-from-0010-to-a-build-without-the-record)
  gives the steps, and CI runs them as written. The controller gets no general downgrade command,
  because other downgrades destroy data.

The first rollback that keeps a standalone schema is across a later migration, to a build that
contains this amendment.

### Verification

- The guard, `check` and the migration command against a real database for the states above.
- The controller: refusal before writers stop, rollback, and recovery of a failed rollback.
- One Docker engine run that upgrades across a synthetic compatible migration and rolls back, and
  one that runs the documented downgrade to the last build without the record.

### Rejected

- The controller reading the record: a second implementation of the rule, outside the image.
- A separate `rollback` command: it would repeat `upgrade` step for step.
- Accepting any newer revision: the same reason as above.
- Letting `recover` return to the previous image after a failed operation without a migration:
  the forward-only rule stays as it is.
