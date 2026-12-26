# Stage C #187 — negative result on high density, useful limited regression fix

Scope: isolated retrieval only. Baseline `e7a74fadb36ed05a8012cc6eb1d4ee7fcc31ac1a`,
Git tree `ea051e26d0e1132a8daee3f3dacaa644de224d0d`; no runtime code, canonical
production data, schema, embeddings, deployment or index changes. No evidence graph
or D/E work. Draft for independent review, not a release recommendation.

## Inputs and measurements

PG16.2, pgvector 0.6.2, UTF-8 C.UTF-8, schema 0008_ingestion_identity, Python 3.12,
NumPy 2.3.5, psycopg 3.3.4. The isolated DB uses actual Alembic migrations and assertion
columns/indexes; fixtures were loaded directly (not ingestion/extraction quality tests).
Synthetic MiniLM vectors are real cached inference, not freshly generated; model/tokenizer
weights not available here. Model SHA256 `10f7a088420252b26caf819236ca2c9d2987afd0fc06fec7553b542a5655a05a`,
tokenizer `2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8` per prior
lab manifest. Cache SHA256s are verified by the runner. Original archive SHA256
`453d712a358189b4283543cc2527e40557b0672c1cd7926c6a97401611413b38`, supplementary
archive `18271a5a8e5d79c20528756a91d2e5844f8f40635af625aa9c14e876da398b24`;
uv.lock `f3f1d2a07b2d90d4b28865a3badf8b61242294199a8b95024c531e09d7484cdd`.
The frozen pre-format fixture source SHA256 is recorded in #187; formatting only and
lint annotations changed it. Reproduction commands in README. Prior public development
fixture and previously evaluated growth families are not blind tests. Six separate new
families (23 rows) have zero cached vectors and ran genuinely degraded/lexical only.

Arms: strict/current question-prefix fallback and vector/RRF (baseline component); scoped
bounded 5-character prefix+term relaxation on weak strict lists (morph); optional registered
alias and canonical topic cues (topic; metadata never a hard inferred filter); same topic
candidate pool with an optional four-rank soft decision-kind boost (intent_fixed).
All use actual PG FTS and pgvector; term relaxation ranks overlap and then same-model
cosine if available. Prefix cues are approximate, not a linguistic lemmatizer or entity ID.
Strict quoted/Boolean query scope is source content; exact protected alphanumeric tokens
are case-sensitive, no prefix matches. Mixed protected/Boolean syntax is rejected rather
than broadened; no general Boolean parser or runtime API. Protected code top-one prioritizes
an explicitly labeled decision, but multiple rows with the same code remain discovery
candidates and do not establish identity. Metadata perturbation seed 183.

Primary retrieval 50 per channel/100 raw slots max, top5/10/25 and full union; fixed-pool
rerank changes order only. Scope filtering uses SearchService.filtered for every candidate
channel; alias input is a supplied explicit registry snapshot, no oracle aliases. Component
baseline lists and first ten ranks were exactly equal to actual SearchService for 34 calls
(10 public, 12 at each growth endpoint); not an entire service-path parity proof.
Retained channel row counts (`text`, `semantic`) and union `pool_size` in JSON are means;
bounded limit applies to SQL returned rows before dedup as well. `sql` counts candidate
statements only; excludes alias lookup/projection creation and one extra select for applicable
intent rerank. `cached_query` is available cached vector fraction, not inference count or timing.
Exact path bypasses semantic lookup although an available cached vector may be supplied by
harness. Positive metrics use one decision ID and two evidence rows; exact asks for the decision
row. `irrelevant_top5_count` counts rows not in the known gold list, not adjudicated semantic
irrelevance. `literal_match_nonempty` and `abstained_proxy` are inverse literal identifier
availability; do not interpret as semantic confidence or an answer/abstention classifier.

## Public synthetic regression

| Arm | Target rank in eight forms | top3 | absent ID candidate pool | forbidden row via exclusion |
|---|---|---:|---:|---:|
| Baseline | 7,1,5,5,1,1,7,7 | 3/8 |16| yes |
| Morph |1,1,1,1,1,1,1,1|8/8|0|no|
| Topic |1,1,1,1,1,1,1,1|8/8|0|no|

Original fixture target vector was in every pool already. MRR@25 .479→1, nDCG@10
.597→1. Improvement is ranking for this small fixture, not evidence of broad candidate recall.

## Density controls (40 decisions, 10 crossed source templates, five correlated formulations)

| Added competitors / decision | 0 |1|3|5|10|20|50|100|145|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Keyword decision@5, all arms, growing AND fixed |31|28|21|6|3|0|0|0|0|

Fixed corpus = 6,000 records with unrelated filler carrying same topics. Growing is 200–6,000
including 80 superseded records. At related maximum (200 natural queries):

| Arm | decision@5 short/indirect/RU/EN/PL (/40 each) | decision@5 total | complete pool | complete@5 direct (/120) | exact decision@1 (/40) |
|---|---|---:|---:|---:|---:|
| Baseline |0/16/8/6/8|38/200|0/200|0/120|22/40|
| Morph |0/16/8/6/12|42/200|0/200|0/120|40/40|
| Topic |0/16/8/6/12|42/200|0/200|0/120|40/40|
| Intent on topic fixed pool |0/16/8/9/16|49/200|0/200|0/120|40/40|

At growing density zero, complete pools baseline 6/200, morph 10, topic 160, intent 160;
fixed-size zero-density baseline 5/200, morph 9, topic/intent 25 (same-sized unrelated filler
shares topics). This demonstrates metadata crowding and missing subject cues in separate
rationale records. All arms lost 77.5pp keyword decision@5 with growth; no arm meets
pool≥95%, keywords≥85%, direct complete@5≥90%, growth≤5pp. Only protected decision@1
passes in template control; baseline could return reason first and therefore exact decision@1
is not equivalent to exact record-any@1. Related-density rank gains are modest and no evidence
pool is rescued. Per-formulation decision@1/3/5/10/25, candidate decision recall, full pool,
complete@5, MRR@25, nDCG@10, returned counts and latency are recorded per density in results.

At max density RU+EN and RU+PL matched manual query control (conditional on no lexical hit,
40/40 qualify): single 1×50/channel vs two 2×25/channel yields 8/40 each; complete pool
0/40 each, mean 50 retained rows. Two vs one cached vectors, no new translation model or
network. Identical client/server fusion of identical lists is algorithmically equivalent;
no actual separate client transport benchmark or generation of language rewrites. This
conditional control uses the already measured baseline to define the eligible set, not an
implementation with hidden extra operational budget. No benefit shown for default multi-query.

Sparse/wrong metadata perturbation at density 145: missing topics with 35% probability,
an unrelated topic on 15%, 35% decision kind replaced with user_fact; exact canonical content
and all vectors unchanged. Decision@5 short remains 0; RU 8, EN 6, PL 12 in morph/topic
and 8/9/15 after intent rank. Complete pools still 0. Do not treat synthetic corruption rates
as prevalence. No oracle subject dictionary and no inference of entity aliases.

## Six independent synthetic source families, degraded only

| Arm | Direct decision@5 | Direct complete@5 / pool | cross-language 1 / 2 decision@5 | exact decision@1 | absent discovery nonempty |
|---|---:|---:|---:|---:|---:|
| Baseline |2/6|1/6|0/6 / 0/6|6/6|0/5|
| Morph |6/6|5/6|0/6 / 1/6|6/6|1/5|
| Topic |6/6|6/6|0/6 / 1/6|6/6|1/5|
| Intent fixed |6/6|6/6|0/6 / 1/6|6/6|1/5|

This split includes a common name, duplicate code, wrong type, sparse topics, negated
purchase, other actor's purchase and unknown entities; it is tiny and does not establish
hybrid generalization. 6/6 Wilson 95% interval ~61–100%; 1/5 irrelevant discovery page
Wilson interval ~4–62%. Baseline no candidates in 5/5 degraded no-answer cases, relaxed arm
one nonempty case: known broad relaxation risk persists, not evidence of a false answer.
No natural-query support classifier: all natural queries abstain in the literal-only proxy,
including answerable ones. Zero exact-literal false offers on two absent protected IDs across
public and new set; even pretending independence, exact one-sided 95% upper bound 77.6%,
far from 2%. No false-support or complete-answer SLA established. Typed metadata is not
proof of actor, completion or a claimed purchase. Collision returns two valid literal rows,
so neither is automatically declared uniquely supported. No RRF confidence threshold.

Strict checks: original fixture exclusion plus source-content quote, AND/OR and unary NOT
controls, case-sensitive/partial ID and explicit alias scope, status/time/topic/sensitivity
scope (24 probes per arm with cached vector/degraded variations, plus protected/explicit
probes). Zero tested scope violations. Baseline actual cursor pages (5+5=10) verified; experimental
prototype has fixed ordered list only, no MCP pagination contract, cursor/security and all
filter combinations remain untested. Explicit phrase is PostgreSQL lexical phrase semantics,
not character-level byte matching. Mixed protected identifier/Boolean expressions fail closed.

## Cost and limits

Local PG service control p95 27.64ms at 200, 60.22ms at 6,000 (12 calls each; cached vectors,
not full model/network). Max growth RU per-formulation component p95 baseline/morph/topic/
intent 47.53/52.39/62.81/64.38ms; short 29.25/48.28/54.83/54.91ms. RU returns mean lexical
0/50/50/50 and vector 50 each; candidate SQL count 3/4/4/4, intent extra metadata select.
No homelab SLA conclusion. Full 18-snapshot runner wall 308.26s, process CPU 76.29s, peak RSS
373,348 KiB (Python including cached vectors, not model/DB); shared local environment, timing
not randomized and another constraint probe overlapped later fixed-size runs. SQL-only timings
exclude model load/encode, projection construction and network; no PostgreSQL server CPU/RSS
or model memory overhead measured. Home reference p95 and 1.2× limits unverified.

## Decision and unresolved work

Retain current product retrieval path. Investigate narrow exact-identifier and scoped prefix
regression correction separately, but do not release these arms together as a general solution.
The missing decision candidates at high density show that ranking alone cannot solve the issue;
metadata-only subject overlap is insufficient when unrelated filler carries shared labels.
Fresh authorized isolated offline MiniLM inference on a larger independently frozen corpus is
required before a broader design decision; independently assess truly discriminative subject
channels, calibrated insufficient evidence and real client behavior. No D evidence expansion
implemented, no inferred facts, no production data touched. No release or merge. Source-family-
cluster intervals, independent hybrid held-out, fully automatic rewrite, mixed Boolean/ID
coverage, richer intent cues, complete negative-set false support, production-shaped model
resource measurements and experimental pagination remain gaps, not claimed successes.
