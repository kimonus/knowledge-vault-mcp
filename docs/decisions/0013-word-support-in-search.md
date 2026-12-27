# ADR 0013: Report word support instead of thresholding similarity

## Context

Semantic ranking always returns a full page, also for identifiers and subjects the vault does not
hold (#183). The rank-fusion score says nothing about relevance, and cosine thresholds would have
discarded most correct pairs measured in the issue. Inflected or partly matching keyword queries
had no text candidates at all, and `-word` exclusions were undone by semantic ranking.

## Decision

- Keep every candidate; add `support` to the page and `match` to each result, stating only what
  the words show. The client judges semantic candidates.
- When strict, question and prefix stages are all empty, let a query of one to three terms match
  word beginnings, weighted 0.2 so it lifts a semantic candidate rather than overriding the
  order. Questions, digits and explicit query syntax are excluded, which keeps ADR 0008's empty
  result for unanswerable questions.
- Apply exclusions to both channels, and leave excluded words out of the query embedding.
- No schema migration, re-embedding, model change or similarity threshold.

## Measured

Held-out synthetic set frozen before the change (`tests/quality/heldout_183.py`), real
embeddings, 36 answerable and 12 unanswerable queries. Before and after: first place 0.75 and
0.86, top five 0.86 and 0.94, MRR 0.80 and 0.90, nDCG@10 0.82 and 0.91; unanswerable queries
presented without any warning 12 and 0 (four show `partial` because a word is shared);
excluded records returned 3 of 3 and 0 of 3. The set is small, synthetic and written by the
author of the change.

On 50 sampled records of a deployed catalogue, keyword queries, the relaxation changed nothing
in the top five and moved some targets down below it (Russian: 6 improved, 9 worsened; English:
1 and 2). No weight or term limit tried changed the top five by more than one. **No benefit on
real data is claimed**; it serves the inflection cases reported in #183.

## Limits and rollback

`support` describes the selected lexical candidate stage across the query before pagination,
not factual relevance. A correct answer in another language or wording can have no lexical support;
an unrelated record can have it. `match=semantic` means the result has no support from the selected
text candidate channel, not that it shares zero query words. Candidate limits and fallback
selection contribute to this distinction. Neither label verifies an answer or establishes its
absence. Reverting the code restores the previous ranking and response; no data changes are involved.
