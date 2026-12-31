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
- The standalone schema guard still requires the exact head (#241).

## Alternatives

- A list in chart values: a stored release cannot know later revisions.
- Accepting every unknown revision: starts old writers on contracted schemas.
- A comment on `alembic_version`: needs the same migration and is harder to constrain and test.
