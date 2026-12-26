# Stage C correction v2 — bounded delta, not a new density experiment

Original measured files and REPORT.md remain frozen at 6fe6b7c9. This document supersedes
the specific label, constraint, identifier and timing claims below. No general retrieval
change, production data or fresh inference. No tuning to improve the density result.

## C1 — negative-answer label audit

The original five "absent" independent-family questions subdivide into three insufficient-
information questions (invented identifier, dinosaur recipe, sundial), one supported
negative (Ember: direct denial of purchase), and one other-actor case (Rumi: the nearby
orchard's purchase was not ours; not proof of an unrestricted negative across all time).
Remaining labels: the six selection + reason groups refer to choices, not purchases.
Code lookup asks for a particular decision row in the old metric, not unique identity.

| Category | n | Baseline evidence pool/top5 | Morph/topic/intent evidence pool/top5 |
|---|---:|---:|---:|
| Supported negative |1|0/1|1/1|
| Other actor |1|0/1|0/1|
| Insufficient information |3|N/A|N/A|

All three insufficient-information queries had empty discovery pools in all arms.
Wilson 95% upper 56.15% (0/3); for the positive evidence hit 1/1, interval 20.66–100%;
for 0/1, 0–79.35%. These are tiny synthetic case counts, not field estimates.
The previous sole nonempty absent page contained three Ember rows, including the direct
denial. It was not an irrelevant page. Other actor was not evidence-hit. The revised
evidence metrics reconstruct bounded relaxed cue membership and cross-check original
0/5 vs 1/5 nonempty and 0 vs 3 total lexical rows; no SQL rerun. No false semantic support,
answer accuracy or operational abstention is measured. The original absent aggregate is
not overwritten.

## C2 — explicit syntax and scopes

For experimental arms, recognize explicit AND/OR/NOT case-insensitively outside quotes,
normalize before lexical retrieval, and apply original-content scope to both channels.
Reject incomplete/unsupported explicit grammar and mixed protected identifier/Boolean
before fallback, including unary minus. Parentheses without explicit operators remain
natural punctuation in historical PL questions. Strict syntax bypasses query relaxation.
Baseline is kept unchanged. PostgreSQL determines lexical semantics and precedence.

Added required/forbidden membership controls for each pool, positive AND/OR/phrase and
exclusion, lower/mixed case, aliases, protected expressions, scope and literal collision.
Scope probes now count distinct vector modes (20 not 24 per arm in original fixture).
For cached real query `воробьёв -проса`, rank of forbidden target in unfiltered cosine pool
is 12 of 16, verified offline against both exact cache hashes. SQL test adds a new
legitimate lexical positive row without a fake embedding. New independent-family explicit
queries lack real cached query vectors; their SQL tests are degraded-only. No query vector
is borrowed from another formulation.

## C3 — identity, budgets, timing

Independent pure identifier queries have scoped literal row counts 4,1,1,1,1,1 under
the original default status-only scope. Under stricter normal/nonexpired scope AZR-732
has two matches. Equal kind means UUID determines rank one; replacing the competitor
with a different synthetic string reverses ordering. Growth 40/40 decision rank-one
reflects explicit decision-kind priority. Single literal row never establishes entity
identity. A depth+1 read detects ambiguity even at depth=1; count is a lower bound,
not a globally unique identity count. SQL raw row counters now include this lookahead.

Original conditional dual experiment performs separate eligibility baseline (1×50)
plus 2×25 when eligible, i.e. 3 cached vector accesses and 100 total retained semantic
rows per eligible case, not two accesses for the entire evaluation. The conditional
paired two-arm comparison alone is 2×25 vs 1×50. New code reports actual eligibility
and dual query/SQL/raw rows separately. No fresh model call, translation or client
transport. Original intent-fixed timing contains metric work; treat as contaminated.
New timer stops immediately after rerank.

## Verification and availability

Original executor environment lacked old PostgreSQL binaries and runtime dependencies.
Four autonomous unittest cases passed before an abrupt executor disconnection.
Offline audit reproduced corrected denominators, evidence hits, UUID reversal and cached
vector rank (see results/correction-v2-observed.json). Environment then went offline
before upload. Corrective source was reconstructed through GitHub connector, so the exact
posted commit has NOT been locally executed; run the narrow tests again. Original
measurements are unchanged.

```sh
python -m unittest scripts.retrieval_c.test_correction_v2 -v
python -m scripts.retrieval_c.correction_v2 --report /tmp/correction-v2.json
```

With a fresh isolated database and required local dependencies, rerun the documented
checks.py command against the previously migrated disposable schema only. No migration
or production action was performed in this corrective assignment. New SQL constraints,
combined vector/FTS behavior, new cost counters, and corrected timings are unexecuted
until the DB lab is restored. Offline cosine witness alone does not establish SQL scope.
Fresh model inference, full experimental pagination and unsupported grammar remain gaps.
