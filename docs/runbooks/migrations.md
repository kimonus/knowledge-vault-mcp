# Database migration and rollback

## Standalone migration prerequisite

The [standalone Docker controller](docker-standalone.md) invokes the explicit migration command,
`knowledge-vault-migrate`, loads the database URL through the shared settings, including the
optional [secret-file setting](standalone-secret-files.md). It requires exactly one shipped
Alembic head, obtains a PostgreSQL session advisory lock, runs `alembic upgrade head` on that
same session, and succeeds only if the database reports exactly that head. A concurrent invocation
using the same command fails promptly. The lock is released on completion or connection close.

The lock only serializes cooperating invocations of this command; the existing Helm job and a
direct `alembic` invocation do not take it. Stop all writers and other migration tools before an
upgrade. The command itself does not start services; the Docker controller stops writers and
uses the standalone schema guard before making them ready. It does not imply safe downgrade.
Preserve and restore-test a backup first;
recover a failed upgrade by restoring into an isolated instance rather than assuming downgrade is
safe. Do not expose the database URL in arguments or logs.

## 0.6.0 temporal evidence / migration 0006

0006 creates an empty evidence table, checks, indexes and an immutability trigger; it never updates
legacy assertions or invents chronology. Restore-test a backup, rehearse disposable upgrade and
run all gates before rollout. Use the chart migration Job, refresh client schemas/flush skill,
then verify both import orders and current/history with an authenticated deployed client. Read
API logs and restart counts afterwards; local MCP tests do not prove a live deployment.

Use `get_knowledge_temporal_diagnostics` before/after gradual enrichment. Counts are metadata
coverage, not truth. Submit new reviewed evidence through normal flushes, preserving source keys
and payloads. Attach reviewed evidence to existing legacy assertions through the admin-only
attachment operation; ordinary flushes can mutate matching legacy rows. Existing IDs, dates,
source rows and correction chains are retained; superseded legacy rows require review first. No
live data enrichment is performed by installation.

Prefer application rollback retaining 0006 ([what old images can do](#rollback)). Old images retain unstructured operations but do not
understand temporal resolution; pause modifications to structured assertions while rolled back,
because old writers lack the correction boundary. `alembic downgrade 0005_knowledge_maintenance`
drops temporal evidence. Stop writers and backup/restore-test before explicitly accepting that
loss; original assertions survive. Re-upgrade creates an empty evidence table. Rebuild answers
by rerunning the resolver on each complete identity, without embedding or LLM calls. See
[temporal operations and limits](../temporal-knowledge.md).

## 0.5.0 / migration 0005

Back up and restore-test before upgrading. 0005 adds assertion metadata with server defaults,
contexts, relationships, aliases, usage aggregates and expiring maintenance receipts. Existing
text, IDs, sources, embeddings and supersession pointers are retained; confidence is not migrated
to verified evidence. The preceding application can read/write on the expanded schema. Prefer
application rollback while retaining it, within the limits under [Rollback](#rollback). Downgrading 0005 destroys its metadata/links/counters;
do not downgrade a real vault merely to roll back application images. Refresh client tool schemas
and the flush skill after migration. Production data repair is a separate previewable operation.

Alembic owns schema changes. The Helm post-install/post-upgrade Job runs
`knowledge-vault-schema migrate`; API and worker init containers run `knowledge-vault-schema wait`,
which lets them start when the database is at their image's head, or at a newer revision that
records that head as compatible ([ADR 0016](../decisions/0016-rollback-across-migrations.md)).
During an upgrade the new Pods therefore do not start until the migration has
run, while the previous Pods keep serving. A migration must stay compatible with the previous
application version for the duration of that rollout: add first, remove in a later release.

Revisions are frozen. Each one spells out its own DDL and must never derive it from
`Base.metadata`, because the models keep changing after the revision is written. A model change
that affects the schema needs a new revision; `alembic check` in the integration suite fails when
models and migrations disagree, and the suite downgrades to base and upgrades through every
revision.

Every new revision declares `OLDEST_COMPATIBLE_REVISION` and records it in
`schema_compatibility`, as `0009_schema_compatibility` shows. Declare the revision itself unless
older applications really may read and write on the new schema; a lower floor needs a tested image
for every revision it covers (`tests/fixtures/schema_images.json`, a `main` commit per revision).

## Before an upgrade

1. Read every migration and its downgrade, lock/space implications, and pgvector compatibility.
2. Take and restore-test a fresh backup.
3. Run `uv run alembic upgrade head` against a disposable copy of production-sized data.
4. Run the full integration suite and measure migration time.

For Kubernetes, deploy the reviewed application image and watch the migration Job:

```bash
helm upgrade knowledge-vault charts/knowledge-vault -n knowledge-vault -f OPERATOR_VALUES.yaml
kubectl -n knowledge-vault logs -f job/knowledge-vault-knowledge-vault-migration
kubectl -n knowledge-vault get pods
```

Do not bypass a failed migration by removing the init containers.

## Rollback

### Application rollback that keeps the newer schema

This works when the rollback target ships `knowledge-vault-schema` (its build contains migration
`0009_schema_compatibility`) and the current revision's floor allows its head:

```bash
helm history knowledge-vault -n knowledge-vault
helm rollback knowledge-vault REVISION -n knowledge-vault
```

A target that cannot run exits at once with `This image cannot run on this database.` in the
`wait-for-migration` log. The previous API Pod keeps serving; the worker stays down until you roll
forward or follow one of the paths below.

### Targets built before `0009_schema_compatibility`

They wait forever on a newer schema. This includes the upgrade to the first build with 0009. Either
downgrade the schema **to the head of the image you return to**, from the newer image, or restore
the pre-upgrade recovery point. To leave the first build with 0009 for one with head
`0008_ingestion_identity`:

1. Scale the API and worker Deployments to zero and stop other writers.
2. Run `alembic downgrade 0008_ingestion_identity` in a one-off Job of the **newer** image, with
   the migration Job's environment. It only drops `schema_compatibility`.
3. `helm rollback` to the earlier release.

For the published `v0.8.1` (head `0006_temporal_evidence`) restore the backup taken before the
upgrade: downgrading that far loses data or is refused. Never `alembic stamp` a revision, and
never remove the init containers.

### Schema downgrade and restore

Prefer a forward corrective migration. Use `alembic downgrade REVISION` only when the reviewed
downgrade is data-preserving and the old application remains compatible. For destructive or failed
data migrations: stop writers, restore the verified pre-upgrade backup into a clean database,
deploy the matching old application/chart, validate, then switch the private endpoint. Preserve
the failed database for investigation.

Never run schema downgrade and `helm rollback` blindly: Helm rollback does not reverse database
state.
