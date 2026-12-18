# Retrieval scalability benchmark

The benchmark migrates an empty PostgreSQL 17 database in a disposable local Docker container
and exercises the normal retrieval service on a generated corpus. The application and migrations
use their existing exact queries. An experimental HNSW index and query rewrite exist only inside
the benchmark.

## Reproduce the study

Run the full benchmark from the repository root with the development dependencies installed
and access to the local Docker socket.

```bash
uv run python scripts/ci/benchmark_retrieval.py \
  --samples 6 --output /tmp/knowledge-vault-retrieval.json
```

The driver binds a random loopback port, generates the database password, pins the same pgvector
image digest as the integration tests, and removes its own container and volume when finished.
The benchmark database, generated records, and index can require several gigabytes of free Docker
storage and several minutes of CPU time. The server has a two-CPU quota, 1,500 MiB memory limit and
15-minute statement timeout. Use a shell with default Knowledge Vault settings. The driver
records a JSON checkpoint after each finished size. The following invocation exercises both arms
on a small corpus.

```bash
uv run python scripts/ci/benchmark_retrieval.py \
  --sizes 1024 --ann-sizes 1024 --samples 1 --output /tmp/retrieval-smoke.json
```

### Workload and measurements

- The corpus grows through 5k, 10k, 25k, 50k, 100k and 250k assertions. The HNSW comparison uses
  5k, 50k and 250k. The fixture has 32 groups of synthetic equipment assertions, 384-dimensional
  clustered vectors, source links on approximately one-quarter of rows, a selective `workshop`
  topic, confidence metadata, pending and old-model vectors, and some superseded records.
  COPY loads synthetic fixtures through the real schema and text-vector trigger. A vacuum/analyze
  follows each growth step to regularize statistics and GIN state. At comparison sizes the exact
  phase runs first, followed by index build and the experimental phase on the same corpus.
- The service workloads include first-page lexical and hybrid search, the actual second-page
  cursor, direct ID fetch, and 1-, 10- and 50-item candidate checks. A synchronous connection
  replays the captured semantic SELECT and consumes the raw rows for vector-only timing and
  Recall@10. Its prepared-plan behavior can differ from the asynchronous service. Filtered
  searches combine an indexed topic predicate with a query containing the corresponding lexical
  term. The benchmark reports
  steady-state nearest-rank p50/p95/p99, sequential service throughput, and first invocation.
  With six samples p95 and p99 both resolve to the maximum; interpret them as exploratory tail
  estimates. The first invocation can include connection and compiled statement setup. It takes
  place after fixture preparation with the operating-system and PostgreSQL caches uncontrolled.
- Four readers run concurrently with a 100-row synthetic COPY/commit writer. It measures the
  indexed table write cost. MCP validation, real embedding inference, and worker queueing remain
  unmeasured.
  Writer and readers share the disposable server. The first-page service latency excludes JSON
  serialization, which is timed separately. Driver SQL time and usage accounting overlap.
  ORM mapping, fusion, and application logic share the remaining time. The query embedding
  timing covers an in-memory vector lookup.
- Existing `knowledge_vault_search_duration_seconds` metric count/sum deltas are included in each
  phase. SQL call counts and timings use a local-only SQLAlchemy event hook. Plans retain actual
  rows, shared buffer hits/reads, and I/O read time if PostgreSQL exposes it. Those counters cover
  the sampled statements. Database CPU time and current/peak memory cover broader phases or the
  lifetime of the container, as labeled. `pg_relation_size` reports heap and index entries
  separately. TOAST and WAL are outside those figures.
- Each quality arm uses 32 queries. Gold relevance marks four fixtures per group and uses the
  existing benchmark's binary Recall@10 and nDCG@10 definitions. Vector comparisons use exact
  top 10 and exact top 50 on the same corpus for reference. Duplicate ground truth includes
  similarities at 0.649 and 0.651 around the 0.65 threshold and an exact normalized content hash
  match. Ten-result cursors verify page overlap and page-two agreement with the exact path.
  Missing cursors count against second-page coverage. Page-two latency uses only available cursors.

The vectors approximate clustered similarity, hard eligibility filters and deliberate ties.
Distractors reuse a seeded pool of 8,192 noise tails, so larger sizes include repeated distances
by construction. Existing source-first retrieval regression tests provide a separate baseline.
A future indexing decision needs a paired exact/ANN run with the pinned local embedding model,
multilingual and hard-negative cases, repeated index builds, and cold-start runs that control
the database buffer state and report OS cache separately. [Knowledge quality benchmark](benchmark.md)

### Decision criteria

Use the existing quality program’s provisional 500 ms p95 steady-state search budget and a
minimum of two steady-state sequential requests per second. A p95 of two seconds for a 50-candidate
check is an exploratory flush responsiveness target on this host. Use these as local engineering
targets. To justify an ANN rollout at the largest measured
sizes, require at least 2× lower hybrid p95 and 1.5× higher mixed-workload read throughput, with
at least 95% vector Recall@10 in each filter arm, no more than two percentage points of loss in
hybrid Recall@10 or nDCG@10, and zero repeated results across consecutive pages. Any proposed
replacement for exact candidate checking must have zero positives or negatives that disagree
with the exact threshold results.

## Reference run

The application baseline was `5c9942deca0e9998286c67d788c22f615f3fbe86` and the database was
migrated through `0007_usage_analytics`. Measurements ran on an x86-64 Intel Core i3-1315U host
with eight logical CPUs and about 14.7 GiB RAM. Python 3.12.14 used the existing development
environment, whose editable application sources matched the baseline. The relevant libraries
were SQLAlchemy 2.0.52, psycopg 3.3.4, Docker SDK 7.2.0 and prometheus-client 0.26.0. The image
reported PostgreSQL 17.8 and pgvector 0.8.1. The HNSW trial used cosine distance, `m=8`,
`ef_construction=32`, `ef_search=100` and `hnsw.iterative_scan=strict_order`.

The migrated database reported a GIN search-vector index, a GIN topic index and B-tree indexes
including the assertion primary key and unique normalized content hash. The baseline uses exact
cosine ranking. These are measurements of the migrated local schema. The issue's authorized scope
uses disposable databases, so the deployed catalog and workload remain unmeasured.

### Query shapes

Lexical search ranks the rows matching `websearch_to_tsquery` by text rank and assertion ID.
The semantic branch filters for the configured embedding model and ready, non-null vectors,
then orders by cosine distance and assertion ID. At the ten-result page size, each branch
produces up to 50 candidates. Hybrid ranking uses the existing weighted reciprocal rank fusion.
The second-page cursor filters the fused list in the service, so page two repeats the lexical
and semantic retrieval work. Fetch uses the assertion primary key and loads the associated view
and usage data.

Candidate checking first requests matching content hashes in one statement. It then runs one
cosine query per embeddable candidate with the match threshold, eligible statuses, model and
hash exclusion applied. Each query also uses stable distance and assertion ID ordering. The
50-candidate workload made 151 driver calls. Fifty vector scans dominate, accompanied by the
eager source and artifact reads on each result query. The batch exceeds the two-second target
by 25k assertions. A narrower exact candidate projection can eliminate unrelated data loading.
A batching experiment can assess saved round trips and how much scan work remains. A lateral
subquery per vector still evaluates every eligible row for each probe unless the query gains
a selective predicate or avoids repeated distance computations.

The experimental SQL moves the assertion ID tie-break outside the distance-ordered limited
pool. This lets PostgreSQL evaluate a simple HNSW ordering before the outer stable sort.
The outer sort only controls order among returned candidates. The original distance-and-ID
query can also pick HNSW through PostgreSQL 17's incremental sort when the index is installed,
as it did in the 50k unfiltered and candidate plans. Filtered plans can still favor the topic
GIN index and an exact sort over HNSW. An index migration alone therefore requires a quality
check as well as a planner check.

### Results

Exact-path p95 latency in milliseconds on the reference run. Page two uses the ten-result
unfiltered hybrid cursor. The JSON evidence also includes filtered pagination, p50, p99,
sequential throughput, mixed-workload results, timing breakdowns and representative plans.
[Reference measurements and plans](../../evidence/issue-179-retrieval-scalability.json)

| Assertions | Fetch | Lexical | Vector SQL | Hybrid | Filtered hybrid | Page two | Check 1 | Check 10 | Check 50 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5k | 19.3 | 35.4 | 31.9 | 50.0 | 36.3 | 56.9 | 18.7 | 167.4 | 669.5 |
| 10k | 9.2 | 19.7 | 22.9 | 58.8 | 24.5 | 62.5 | 22.7 | 258.3 | 1,093.4 |
| 25k | 9.7 | 24.4 | 55.6 | 95.8 | 19.7 | 89.5 | 46.6 | 474.7 | 2,528.4 |
| 50k | 13.9 | 36.9 | 98.0 | 126.2 | 32.6 | 116.0 | 88.6 | 946.0 | 4,653.0 |
| 100k | 16.6 | 38.2 | 205.0 | 247.3 | 38.2 | 208.3 | 278.0 | 1,812.8 | 9,424.4 |
| 250k | 18.4 | 63.8 | 583.2 | 604.6 | 42.1 | 568.5 | 465.9 | 4,402.1 | 21,394.3 |

| Assertions | Unfiltered hybrid p95 exact / trial | Filtered hybrid p95 exact / trial | Mixed reads/s exact / trial | Vector Recall@10 unfiltered / filtered | Threshold misses |
|---:|---:|---:|---:|---:|---:|
| 5k | 50.0 / 54.8 | 36.3 / 19.5 | 44.05 / 54.71 | 100.0% / 70.9% | 0 / 250 |
| 50k | 126.2 / 70.0 | 32.6 / 41.7 | 4.78 / 26.85 | 84.7% / 100.0% | 32 / 250 |
| 250k | 604.6 / 99.8 | 42.1 / 51.6 | 0.82 / 4.10 | 77.8% / 71.3% | 41 / 250 |

At 5k, unfiltered hybrid Recall@10 fell from 100% to 60.9% and nDCG@10 fell from 0.983
to 0.617 in the service. The synchronous vector replay found 100% exact top-ten set overlap on
the same unfiltered queries. The different adapter, prepared plan, ranking and cutoff ordering
can affect this comparison. The service and replay figures characterize their respective paths.
At 50k, the exact threshold path returned all 250 known near matches with zero false positives.
The experimental path missed 32 of those matches. Both paths found the separate exact hash match.

At 250k, the exact unfiltered hybrid path missed both local targets at 605 ms p95 and 1.76
sequential requests per second. The representative lexical plan used the GIN index and had
zero shared block reads. The exact vector plan used a parallel sequential scan and top-N sort,
with 73,278 shared block reads and 194 ms of summed read I/O timing. The filtered exact plan used
the topic GIN index, evaluated 2,425 eligible rows, and returned 50 candidates in 10.4 ms. Fetch
used the primary key. The 50-candidate workload spent about 21.1 seconds on driver calls on
average, against a 21.4-second p95 service time. Each representative exact candidate query scanned
the table, so its three-result limit did little to reduce distance work.

The trial met the unfiltered speed and mixed-read throughput targets at 250k. Filtered hybrid p95
rose from 42.1 to 51.6 ms, and the sampled filtered vector plan used HNSW and discarded 4,339 rows
at the filter. Filtered hybrid Recall@10 fell from 100% to 89.1% and nDCG@10 from 1.000 to 0.905.
The trial never repeated an ID across the two observed pages, but only 44.7% of the exact filtered
page-two IDs appeared on its second page. Candidate checks missed 41 known near matches while
retaining the separate exact hash match. The exact arm found all 250 near matches at every size.

At 250k, the index took 17.3 seconds to build and occupied 102.1 MiB. The concurrent 100-row write
took 38.7 ms in the exact phase and 239.4 ms in the indexed phase. The measured peak Docker memory
was close to the 1,500 MiB configured limit. These measurements reflect a shared host, sequential
test phases and one mixed-writer batch per phase. Repeated synthetic vectors can make the index
smaller than a graph containing a distinct embedding for every row.

### Decision

Retain exact retrieval and exact candidate checking. The experiment meets the unfiltered latency
target at 250k and misses the filter, quality and duplicate-detection targets. Keep the existing
query and fallback behavior until a candidate optimization clears those gates on the same
workload. Candidate checking crossed its latency budget first, so the next performance experiment
should isolate exact candidate batching and projection changes before testing another index.
The runner drops the experimental index and removes its disposable database.
