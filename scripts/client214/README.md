# #214 measurement: exact-case identifiers, before and after

Experiment only, not for merge. Real pinned MiniLM, disposable PostgreSQL/pgvector, `SearchService` directly (not the
MCP adapter). 225 synthetic records with fixed IDs: the 27 rows of #213 plus identifier families and distractors;
then 20,000 filler rows with random vectors for latency and query plans only. Expected answers exist only in
`measure.py`.

Before: `19094a4`. After: `f52393a`. Run from each source tree with `PYTHONPATH=<tree>/src`:

    python -B measure.py out.json controls213.json persisted213.json <model-path>
    python -B compare.py before.json after.json

`measure.py` was adjusted only in its `EXPLAIN` helper between the before and after runs; queries and records did
not change. Limits: queries were written by the implementer, one machine, small relevance corpus, no independent review.
The two misses (`relay_07` timeout) are kept: 70 same-case "timeout check" records compete with the one fact, and
exact-case promotion does not choose among records with the same spelling.

Correction: commit cf44b43 published a candidate result from an uncommitted earlier revision under the name
`after-f52393a.json` (the rerun had failed in the `EXPLAIN` helper). This file is the actual run of `f52393a`.

## After review S01-S03 (candidate `e0088b0`)

`measure.py` now holds 235 records (ordinary technical terms and mixed-case pairs added) and records pool sizes.
The pair for this round is `before-19094a4-review.json` / `after-e0088b0.json`; the older pair above belongs to
the 225-record set. Pools: the baseline's union of text and vector candidates against the candidate's ranked list,
71 queries, total 3670 and 3670, none larger. The candidate fetches up to `candidate_limit // 2` further rows from
the database, only when the pools hold a casing conflict (7 queries here).

`probe.py` (same arguments, run from the repository root) locates the target of the two misses in each pool;
output in `pool-boundary-e0088b0.txt`.

## After review S04 (candidate `0bd9125`)

Same `measure.py`, records and baseline as the previous round. Two runs: `after-d232a1e.json` (first S04 fix; the
recovery query for an identifier in 2,000 rows got slower, median 133.5 ms) and `after-0bd9125.json` (patterns gated
behind string functions, 112.0 ms). Results, scores and pool sizes of all runs since `e0088b0` are identical. The
frozen set has no mixed-record crowding, so S04 itself is covered by regression tests, not by these numbers.

Correction on the two misses: exact recovery did run for both (`exact_added` 1, `displaced` 1). The target is absent
from the returned top 10 although it is recovered or, for the backticked query, already in the vector candidates.
