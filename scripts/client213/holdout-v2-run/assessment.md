# Stage E holdout v2: pilot assessment (2026-12-27)

Executor's own judgement, not independently reviewed. Synthetic data, disposable stack. One run, no retries.

## Outcome

A real autonomous client completed ingestion and part of answering. **The run is partial:** the cumulative input cap
stopped it after Q09 (1,020,615 of 1,000,000; overshoot 20,615 from the last request of Q09). Q10-Q24 were not
executed and are neither successes nor failures. `status.json` says `ExceptionGroup`: the runner's `BudgetStop: input`
was wrapped by the MCP client's task group. The artifact is left as written.

Preregistration: https://github.com/kimonus/knowledge-vault-mcp/issues/213#issuecomment-8114135005
Runner commit `42e38e3`. Before it: rehearsal without a model passed. Canary (real model, separate database):
1 row, ready embedding, fresh read-only search and answer, write denied. Pass.

## Usage (canary + pilot)

| Input | Uncached input | Output | Reasoning (part of output) |
| --- | --- | --- | --- |
| 1,020,615 / 1,000,000 | 64,928 / 200,000 | 6,635 / 8,000 | 946 |

94% of input was cached context of long single threads. The preregistration forecast that output would bind; input did.

## 1. Ingestion (8/8 scenarios)

- 27 assertions cover the 31 gold units: 29 faithful, 2 partial or distorted, 0 absent.
  - B1: "borrowed" stored as "rented" (`взял напрокат`).
  - C2: the move to Iris and "quiet, no food order" are both stored, the causal "because" between them is not.
- Gold "unsupported" claims stored: 0. Minor actor drift: the wooden box, suggested by the assistant, is stored as a
  user's "considered" option.
- Exact identifiers `Valve-X3` / `valve-x3` and thresholds 24 / 36 kPa preserved and not swapped.
- Metadata: known negative facts labelled `open_question` (no booking, not printed); no topics, sources or temporal
  records; dates exist only in text.
- Calls per scenario: 4 to 7 of 12. Scenario B: two `commit` calls failed with `batch_id must be a UUID`, then the
  client recovered. Scenario A: one item rejected (`workflow_kind_mismatch`), resubmitted and accepted.

## 2. Persistence

27/27 accepted items persisted with identical content, kind, origin and evidence state; 27/27 embeddings ready, no
unfinished jobs; 9 committed batches. Answering changed no content.

## 3. Candidate generation (first hop, 5 searches)

- Vector pool: all 27 rows in every search, because the candidate limit (50) exceeds the corpus. 100% coverage is
  true by construction and **says nothing about candidate recall at scale**.
- Text channel: **0 candidates in all 5 searches** (`text_stage=none`, `support=none`). Every result was semantic.
  Cause not investigated.
- 2 of the 5 searches belong to answerable questions (Q01, Q03); 3 to unknown controls.

## 4. Ranking

Ranking equals vector order (empty text channel). Required evidence: Q01 ranks 2 and 5; Q03 ranks 1, 2, 3. All 5
required rows in top 5. Two searches are too few for a rate. Exact-identifier ranking is **not measured**: Q06 made no
search and Q19 was not executed.

## 5. Evidence recovery

Q04, Q06, Q07, Q08 made no search: the single answering session reused results returned for earlier questions. For all
6 executed answerable questions the required rows had been returned in the session (`metrics.json`). Only Q01 and Q03
test retrieval for their own question.

## 6. Final answers (9 of 24)

| Question | Type | Judgement | Note |
| --- | --- | --- | --- |
| Q01 | answerable | partial | Gives Iris, quiet, no food; says the reason for the change is not stated (follows C2) |
| Q02 | unknown | correct abstention | |
| Q03 | answerable | partial | 68%, wet cloth, not cross-checked; omits that the suspected error is upward |
| Q04 | answerable | complete | |
| Q05 | unknown | correct abstention | |
| Q06 | answerable | complete | casing preserved |
| Q07 | answerable | complete | |
| Q08 | answerable | complete | |
| Q09 | unknown | correct abstention | |

Answerable executed: 6/16. Complete 4, partial 2, wrong 0, abstained 0. Unknown executed: 3/8, correct 3, false
confirmations 0 (one-sided 95% upper bound about 63% at 0/3). The two "partial" calls are strict: read only against the
gold `required` list, Q01 would pass.

## Latency

Ingestion turn median 15.0 s (max 24.0); answer turn median 3.1 s (max 24.7, Q05, includes one automatic provider
retry after HTTP 429). MCP call median 23 ms in ingestion, 99 ms in answering.

## Limits

- One ingestion and one answering session: correlated, not independent clients.
- 27-row corpus, no distractors beyond the scenarios: no claim about production retrieval quality.
- The 429 retry may have consumed tokens that usage events do not report.
- Judgements are by the executor, who also wrote the runner; no independent review.
- v2 inputs are now exposed to the gold comparison. Completing Q10-Q24 would need a supervisor decision; per protocol
  it is not a retry to be run on the executor's own authority.

## Reproduction

Environment variables and dependencies as in `../bridge/README.md`, `PYTHONPATH=<repo>/src`:

    python -B pilot.py rehearsal <new-label>   # no model
    python -B pilot.py pilot <new-label>       # real model, spends the cap
    python -B metrics.py                       # from saved artifacts
