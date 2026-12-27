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
