# Supervisor-specified holdout

[Pre-run freeze](https://github.com/kimonus/knowledge-vault-mcp/issues/198#issuecomment-8087244882). The four scenario families were specified by the supervisor; the lab author implemented them and their labels after the freeze. This is separate from the original development fixture but neither fully independent nor blind. Four positive examples plus two alternate-query versions give six positive cases; four matched hard negatives plus seven boundary cases give eleven negatives. Each family has a topical distractor with higher token overlap than its decision. All six positive decisions miss top-1, including the two alternate queries. For false-link tests, the negative query makes the decision top-1 so expansion is observable. The malformed source is an empty reference; this is not full URL validation.

| Arm | Positive correct / false / abstain | Negative false / abstain | Top-1 discovery / pool discovery | Reason recall / complete | Negative link expansions |
|---|---:|---:|---:|---:|---:|
| Flat | n/a | n/a | 0/6 / 3/6 | 3/6 / 0/6 | 0 |
| Oracle | 6 / 0 / 0 | 0 / 11 | 0/6 / 3/6 | 3/6 / 0/6 | 0 |
| Structural | 6 / 0 / 0 | 4 / 7 | 0/6 / 3/6 | 3/6 / 0/6 | 4 |
| Derived abstention | 0 / 0 / 6 | 0 / 11 | 0/6 / 3/6 | 3/6 / 0/6 | 0 |

A negative expansion means a validated link from the top-ranked decision supplied a target into the returned two slots, even though its case has no gold association. Negative cases are not answer-generation tests. Oracle receives the labeled correct link only as an upper-bound input; all ranking, validation and pooling use visible metadata and candidate links only. Pool discovery is unchanged relative to flat on this small fixture; the top-1 losses already occur in the common lexical ranker and are not attributed to expansion. Oracle cannot expand when its decision is not top-1. The source/episode agreement still does not establish semantic support.

All 17 cases were checked in every arm: zero slot violations (>2 rows), zero visibility/scope violations (returned ID absent from visible rows), and **one duplicate-ID violation per arm**. The duplicate case has two rows with the same ID; the frozen ranker can return that ambiguous ID even though the validator abstains. Duplicate-ID violation counts a selected ID that is duplicated anywhere in the input, or repeated in the returned pool. No scorer retuning or runtime fix was made. Filtering and slot checks are synthetic, not authorization proofs. No client extraction, factual verification, semantic vectors, independent distribution, or production performance is measured.

Reproduce from repository root: `python -m scripts.association_198.holdout > /tmp/holdout-results.json` and compare against `scripts/association_198/holdout-results.json`. Original `lab.py` results remain unchanged.
