# Database migration and rollback

## Standalone migration prerequisite

The [standalone Docker controller](docker-standalone.md) invokes the explicit migration command,
`knowledge-vault-migrate`, loads the database URL through the shared settings, including the
optional [secret-file setting](standalone-secret-files.md). It requires exactly one shipped
Alembic head and obtains a PostgreSQL session advisory lock. An older database is upgraded with
`alembic upgrade head` on that same session, and the command succeeds only if the database then
reports exactly that head. A database at the head, or ahead of it with a record that allows the
head ([ADR 0016](../decisions/0016-rollback-across-migrations.md)), is left as it is. Any other
revision fails and names both. A concurrent invocation using the same command fails promptly.
The lock is released on completion or connection close.

The lock only serializes cooperating invocations of this command; the existing Helm job and a
direct `alembic` invocation do not take it. Stop all writers and other migration tools before an
upgrade. The command itself does not start services; the Docker controller stops writers and
uses the standalone schema guard before making them ready. It does not imply safe downgrade.
Preserve and restore-test a backup first;
recover a failed upgrade by restoring into an isolated instance rather than assuming downgrade is
safe. Do not expose the database URL in arguments or logs.

## Embedding identity index / migration 0010

0010 adds one index on `assertions.embedding_model` and changes no data. Building it holds a
`SHARE` lock on `assertions`: reads continue and writes wait until it finishes (31 ms for 50,000
synthetic records). Applications from migration 0009 may read and write on 0010, so rolling the
application back to one of them keeps the schema. Standalone builds made before #241 require the
exact head: see [going back from 0010](#standalone-going-back-from-0010-to-a-build-without-the-record).
The downgrade only drops the index and its compatibility row.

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

`helm upgrade` to an incompatible image does not fail at once: it fails on its timeout, or after
the migration Job exhausts its retries. Read the reason in the log of the `wait-for-migration`
init container of a new API or worker Pod:

```bash
kubectl -n knowledge-vault logs -l app.kubernetes.io/component=api -c wait-for-migration
```

### Targets built before `0009_schema_compatibility`

They wait forever on a newer schema. This includes the upgrade to the first build with 0009. Either
downgrade the schema **to the head of the image you return to**, from the newer image, or restore
the pre-upgrade recovery point. To leave the first build with 0009 for one with head
`0008_ingestion_identity`:

The downgrade must run from the **newer** image, because an older one does not ship the revision it
has to reverse. Do it before `helm rollback`. If you already rolled back and the Pods are waiting,
either roll forward to the newer release first, or set `IMAGE` in step 2 to the newer image
reference by hand: the Deployment now names the older one.

1. Scale the API and worker Deployments to zero and stop other writers.
2. Run `alembic downgrade 0008_ingestion_identity` from the **newer** image with
   [the downgrade Job](../../deploy/kubernetes/schema-downgrade-job.yaml). It only drops
   `schema_compatibility`. Its labels let it through the internal PostgreSQL NetworkPolicy, so use
   this file rather than a hand-made Job. `RELEASE` is the Helm release, `FULLNAME` the prefix of
   the Deployment names, `APP_NAME` the chart name unless `nameOverride` is set, and the Secret
   and key are your `database.existingSecret` and `database.urlKey`. If your release sets
   `imagePullSecrets`, or your cluster needs a `nodeSelector` or `tolerations` to schedule it, add
   them to the Job's Pod spec (`spec.template.spec`) before applying:

   ```bash
   NS=knowledge-vault RELEASE=knowledge-vault FULLNAME=knowledge-vault APP_NAME=knowledge-vault
   IMAGE=$(kubectl -n "$NS" get deployment "$FULLNAME-api" \
     -o jsonpath='{.spec.template.spec.containers[0].image}')
   sed -e "s|__APP_NAME__|$APP_NAME|g" -e "s|__RELEASE__|$RELEASE|g" \
     -e "s|__FULLNAME__|$FULLNAME|g" -e "s|__IMAGE__|$IMAGE|g" \
     -e "s|__DATABASE_SECRET__|YOUR_DATABASE_SECRET|g" \
     -e "s|__DATABASE_URL_KEY__|database-url|g" \
     -e "s|__TARGET_REVISION__|0008_ingestion_identity|g" \
     deploy/kubernetes/schema-downgrade-job.yaml | kubectl -n "$NS" apply -f -
   kubectl -n "$NS" wait --for=condition=complete "job/$FULLNAME-schema-downgrade" --timeout=180s
   ```

   If the wait fails, stop here. Read the log with
   `kubectl -n "$NS" logs "job/$FULLNAME-schema-downgrade"`, fix the cause, delete the Job and
   apply it again. When it has completed, delete it with
   `kubectl -n "$NS" delete job "$FULLNAME-schema-downgrade"`.

3. Only after the downgrade Job has completed successfully, `helm rollback` to the earlier release.
4. Check that the API and worker Deployments have one replica each again; if one still has zero,
   `kubectl scale deployment/NAME --replicas=1`.

For the published `v0.8.1` (head `0006_temporal_evidence`) restore the backup taken before the
upgrade: downgrading that far loses data or is refused. Never `alembic stamp` a revision, and
never remove the init containers.

### Standalone rollback

Rolling the application back is `upgrade` with the older image. It takes the same backup first:

```sh
python3 deploy/standalone/docker.py --state "$HOME/kv-local" upgrade --app-image "$OLDER_IMAGE" \
  --repository /absolute/private/backup-repository \
  --password-file /absolute/private/restic-password
```

Before it stops anything, the controller runs `knowledge-vault-schema check` in that image and
refuses an image that cannot run on the database. It needs the running `db` service. For a build
without `check` it runs `alembic current`, which fails on a revision the build does not ship, and
refuses on that failure.

A build with `check` keeps a newer schema when the record allows its head: its migration step
changes nothing. `recover` does not treat a rollback differently from an upgrade. Once the
migration step has started, it either continues forward or asks for `pre_upgrade_snapshot` to be
restored with `previous_app_image` into a new instance, even if nothing was migrated.

### Standalone: going back from 0010 to a build without the record

Standalone builds made before #241 run only at their own head. To return to one with head
`0009_schema_compatibility`, downgrade from the newer image first and then `upgrade` to the older
one. Only this downgrade keeps the data; to go further back, restore a recovery point instead.
The controller has no downgrade command, and these steps are rehearsed with Docker only.

Run them from the repository root, with no controller command running at the same time: they do
not take the instance lock. `STATE` is the absolute path of a healthy instance. The first command
stops the whole instance, and only the database is started again.

<!-- standalone-downgrade -->
```bash
set -euo pipefail
: "${STATE:?set STATE to the absolute instance path}"
unset "${!KV_@}" "${!COMPOSE_@}"
field() {
  python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' \
    "$STATE/config.json" "$1"
}
compose() {
  docker --context "$(field context)" compose --env-file "$STATE/compose.env" \
    -p "$(field project)" -f deploy/standalone/compose.yaml \
    -f deploy/standalone/compose.docker.yaml "$@"
}
python3 deploy/standalone/docker.py --state "$STATE" stop
compose up -d --wait db
compose --profile migration run --rm --no-deps -T --entrypoint alembic migrate \
  downgrade 0009_schema_compatibility
```

Then run `upgrade` with the older image, as above. Do not run `start` or `recreate` in between:
the newer image would apply 0010 again.

### Schema downgrade and restore

Prefer a forward corrective migration. Use `alembic downgrade REVISION` only when the reviewed
downgrade is data-preserving and the old application remains compatible. For destructive or failed
data migrations: stop writers, restore the verified pre-upgrade backup into a clean database,
deploy the matching old application/chart, validate, then switch the private endpoint. Preserve
the failed database for investigation.

Never run schema downgrade and `helm rollback` blindly: Helm rollback does not reverse database
state.
