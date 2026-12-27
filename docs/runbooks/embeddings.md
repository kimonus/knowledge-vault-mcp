# Embedding model cache, migration, and rebuild

For [standalone Docker](docker-standalone.md#offline-semantic-search), initialize with a verified
local snapshot via `--model-dir`; use the controller's schema-guarded `reembed` command to enqueue
existing lexical assertions. Downloads remain disabled. API and worker each use one model copy
and their own memory limit; the Kubernetes cache/PVC instructions below remain independent.

Inspection ranked search shares the existing API embedding-provider object and its single-load/
single-encode discipline. Exhaustive browse, lexical enumeration and catalogs never call the
embedder. Core inspection adds no model process/cache/PVC, and a future BFF must not load one.

When `KNOWLEDGE_VAULT_EMBEDDINGS_ENABLED=false`, the worker still runs scheduled cleanup and
records its heartbeat, but does not load a model or claim existing embedding jobs. Pending jobs
remain queued for a worker started with embeddings enabled. Roll out the worker after changing
the setting. The explicit re-embedding command remains a separate operator action.

Every vector and embedding job records an embedding identity: the configured model followed by the
inference contract, `<config.embeddingModel>#tokenizer-json-v1`. The configured value is still what
gets loaded. The schema uses 384 dimensions. Changing
dimensions requires a reviewed database migration; changing only the model at the same dimension
requires a full rebuild.

## Provide the model

Pods never download weights: the provider loads local files only and the chart sets
`HF_HUB_OFFLINE=1`. Populate a PersistentVolumeClaim once, in a controlled step with network
access, then mount it read-only through `modelCache.existingClaim`:

```bash
# On a trusted machine or in a one-off Job that mounts the claim read-write at /models.
HF_HOME=/models python -c "from sentence_transformers import SentenceTransformer; \
SentenceTransformer('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')"
```

On a single-node cluster the same step can run on the node with the application image, which
already contains the libraries, writing into the host directory that backs the claim:

```bash
docker run --rm -u "$(id -u):$(id -g)" --read-only --tmpfs /tmp --cap-drop ALL \
  -e HOME=/tmp -e HF_HOME=/models -v /path/to/model-cache:/models \
  --entrypoint python IMAGE -c "from sentence_transformers import SentenceTransformer; \
SentenceTransformer('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')"
```

Then confirm that it loads the way a Pod will load it—without a network, read-only, as the Pod's
user—before enabling embeddings:

```bash
docker run --rm -u 10001:10001 --network none --read-only --tmpfs /tmp --cap-drop ALL \
  -e HF_HOME=/models -e HF_HUB_OFFLINE=1 -v /path/to/model-cache:/models:ro \
  --entrypoint python IMAGE -c "from sentence_transformers import SentenceTransformer; \
print(SentenceTransformer('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', \
local_files_only=True).encode(['check']).shape)"
```

The cache directory name under `hub/models--…/snapshots/` is the model revision; record it.

The chart sets `HF_HOME=/models`, so the default `config.embeddingModel` identifier resolves from
that cache. Alternatively copy a model directory onto the volume and set `config.embeddingModel`
to its path, for example `/models/paraphrase-multilingual-MiniLM-L12-v2`. Record the model
revision you verified.

For local development only, `KNOWLEDGE_VAULT_EMBEDDING_ALLOW_DOWNLOAD=true` lets the first call
download the model into the user's Hugging Face cache.

### Memory

The default model occupies about 1.3 GiB in each process that loads it (measured on the reference
deployment: 1.1 GiB peak while loading, 1.27 GiB in the worker after embedding 1,726 assertions).
The worker loads it when it starts embedding; the API loads it on the first search. Each
process holds exactly one copy: requests that arrive during the load wait for it. Release 0.1.0
did not guarantee that—simultaneous first searches each loaded a copy and exhausted the limit. The chart's
default limits (2 GiB each) allow for that. Do not lower the API limit below that unless
`config.embeddingsEnabled` is `false`, or the first search will have the Pod killed for memory.

If the model cannot be loaded, the provider fails fast and retries the load once a minute:
`/health/ready` reports `"embedding": "degraded"`, search answers from full-text results, and
embedding jobs retry with backoff until they are marked dead.

### CPU threads

Before lazily importing the embedding runtime, API and worker default to an
`OMP_NUM_THREADS` value derived from readable Linux cgroup v1/v2 CPU quotas,
bounded by the process CPU affinity. Fractional quotas round down to a minimum
of one thread. This also applies to standalone containers with CPU quotas.
Unrestricted or nonstandard mounts without a readable quota retain the library
default. Set `OMP_NUM_THREADS` (or `MKL_NUM_THREADS`) explicitly in the process
environment to override this behavior, for example via Helm `extraEnv`.
Restart the affected process after changing quotas or overrides. This setting
does not change the embedding identity or require a rebuild. The actual
performance impact depends on the CPU, model, quota and workload.

## Rebuild or change the model

1. Verify license, provenance, digest, dimensions, multilingual quality, memory, and latency of the
   replacement model offline. Keep assertion data local.
2. Add the new model to the cache volume as described above.
3. If dimensions change, add a new vector column/index in a forward migration first; do not
   rewrite the only working vector in place.
4. Set `config.embeddingModel` and roll out the API and worker together. A worker embeds only
   jobs queued for its identity, and search compares a query only with vectors of that identity,
   so assertions not yet rebuilt are served by full-text search rather than by vectors from the
   other model. Such responses carry `embedding_degraded: true`.
5. Enqueue the rebuild in a worker Pod. The command can be rerun; it requeues completed, retrying,
   and dead jobs for the current identity and leaves jobs that a live worker holds:

   ```bash
   kubectl -n knowledge-vault exec deploy/knowledge-vault-knowledge-vault-worker -- \
     knowledge-vault-reembed
   ```

6. Monitor `current_embedding_jobs` in `get_knowledge_statistics` until it shows no pending,
   claimed or retrying job. Its dead jobs failed: fix the cause and rerun the command.
   `embedding_jobs`, and the worker's `knowledge_vault_embedding_queue_depth` metric on its
   metrics port, also count jobs of earlier identities, so they need not reach zero.
7. Compare a fixed multilingual query set for relevance and fallback behavior.

The same command recovers jobs that were buried after a model outage: fix the cause, then requeue.

To recover from a bad model, set `config.embeddingModel` back and rerun the rebuild. Vectors are
overwritten per assertion as each job completes, so the previous model's vectors are not kept
side by side; keep the previous cache until the rollback window and a verified backup have
passed.

## Tokenizer loading

`tokenizer.json` is authoritative. The default snapshot declares `model_type: bert` but ships a
Unigram tokenizer. In upstream revisions before `e8f8c211`, `tokenizer_config.json` names no
tokenizer class and the generic library loader silently rebuilds it as WordPiece; `e8f8c211`
names `PreTrainedTokenizerFast` and loads correctly with the generic loader too. The provider
therefore loads the validated `tokenizer.json` (identified by SHA-256) itself. For any other
model it keeps the library's tokenizer and refuses the model, as a load failure, when that
tokenizer's algorithm differs from the file, or when neither `tokenizer.json` nor `vocab.txt`
exists. This compares only the algorithm: other differences, and a snapshot that was re-saved
after the library had already rewritten its tokenizer, are not detected. Use the upstream files.

## Upgrade to the `tokenizer-json-v1` identity

Every deployment with embeddings must rebuild once, including those whose model was not affected:
vectors stored under a bare model name cannot be classified, so none of them is trusted. No schema
migration is involved and stored assertions are not modified apart from their derived vectors.

To judge beforehand whether existing vectors were affected, without changing anything: read
`tokenizer_config.json` of every snapshot that may have produced them. A `tokenizer_class` of
`PreTrainedTokenizerFast` with the validated `tokenizer.json` points to correct vectors; a missing
one points to defective vectors. This does not change the steps below: nothing stored says which
snapshot produced a vector, so the release does not exempt any.

1. Take and verify a backup.
2. Stop the old worker, then replace the API and worker together. A replica of the old release
   reads and writes only under the bare model name: it never compares its vectors with new ones,
   but what it writes stays outside the new release's semantic search.
3. After the last old replica is gone, run `knowledge-vault-reembed` (step 5 above). Run it again
   if an old replica was still writing when you first ran it.
4. Wait until, in `get_knowledge_statistics`, `embeddings_awaiting_rebuild` is 0 and
   `current_embedding_jobs` shows no pending, claimed or retrying job. Jobs under the old name do
   not count towards this.

Between upgrade and completion:

- search excludes vectors of the old identity, answers from full text plus whatever is already
  rebuilt, and reports `embedding_degraded: true`;
- `check_knowledge_candidates` reports the same and also matches unrebuilt records by shared
  words. That is weaker than vector matching: a reworded or translated duplicate can be missed,
  so avoid large flushes until the rebuild has finished;
- the watchdog reports `embeddings_awaiting_rebuild`;
- jobs queued under the old name are never claimed by new workers. The rebuild queues a new job
  for every assertion; the old rows stay in `embedding_jobs` and need no action. They keep
  counting in `embedding_jobs` and the queue depth metric, but not in `current_embedding_jobs` or
  the oldest-pending age. A dead old job also keeps raising `embedding_jobs_dead`.

### Rollback

A rebuild overwrites the single vector column, so going back to the previous image needs another
rebuild with that image's `knowledge-vault-reembed`. Until it completes, the previous release
excludes all rebuilt vectors and, unlike this one, does not report it: search looks healthy while
being full-text only, and candidate checking can miss near duplicates. It would also restore the
defective tokenization. Rolling back before any rebuild needs no vector work, except that records
written by the new release are not embedded by the old one until it re-embeds them.

## Dashboard model isolation

The [Dashboard image](dashboard.md), including Explorer/Portal, has no model loader, embedding dependencies or model mount.
Ranked queries use the core inspection API and its existing embedder. Browse/catalogs require no
model. The BFF has no database fallback or second Container, and its removal does not affect the
API/worker model lifecycle.
Helm never mounts `modelCache.existingClaim` into dashboard. A dashboard-only upgrade/removal
must preserve core Pod UIDs and their existing model instances; verify concurrent first ranked
browser reads through the deployed path before claiming that model behavior is proven.
