# Association formation: bounded negative (#198)

[Freeze](https://github.com/kimonus/knowledge-vault-mcp/issues/198#issuecomment-8087131735) and [exact rule](https://github.com/kimonus/knowledge-vault-mcp/issues/198#issuecomment-8087143596) preceded measurement. This offline lab changes no server contract. Run from repository root: `python scripts/association_198/lab.py` and `python -m unittest tests.quality.test_association_198 -v`.

## Result

The zero-false-link screen fails: two structurally accepted correct claims and **one structurally accepted false claim** out of 15 inputs, with 12 abstentions. In the false case the client supplies the same source and episode on an unrelated reason. Equality of metadata cannot prove support or causality. Oracle upper bound assumes correct links and abstains on negatives; it is not an implemented validator. The derived arm always abstains; it does not demonstrate a useful inference method.

| Arm | Correct / false / abstained | Reason recall | Complete | First-slot decision | Decision in pool |
|---|---:|---:|---:|---:|---:|
| Flat | n/a | 0/2 | 0/2 | 2/2 | 2/2 |
| Oracle | 2 / 0 / 13 | 2/2 | 2/2 | 2/2 | 2/2 |
| Structural | 2 / 1 / 12 | 2/2 | 2/2 | 2/2 | 2/2 |
| Derived abstention | 0 / 0 / 15 | 0/2 | 0/2 | 2/2 | 2/2 |

Only two positive scenarios and two closely related queries: counts are illustrative, not estimates of accuracy. First-slot discovery is identical by construction; full-pool discovery equals baseline here but could degrade because expansion consumes one of two raw slots. The false link is a structural pass, not verified evidence. No silent merges occur: all operations are pure functions over synthetic rows. Scope/status filtering and no raw transcript graph are modeled, not production-tested. The original hand-authored fixture was used during development and is intentionally adversarial; the separately frozen [holdout](HOLDOUT.md) is not blind or fully independent; no statistical or real-client generalization follows. Lexical overlap is not semantic retrieval. No real vectors were used.

## Boundary and existing contracts

The current `AssertionInput` has `claim_key`, `target_assertion_id`, `occurrence_id`, `sources`, `supersedes_id`, and optional temporal evidence. Identity ambiguity is rejected during ingestion; an occurrence is not independent verification. `SourceInput` carries URL/title/publisher/retrieval time, not an asserted causal relation. `LinkInput` supports explicit endpoints and relation kind; `MaintenanceService.link` checks existence, self-links, selected cycle/position constraints and `resolves` direction. It does not validate causal source grounding. Inspection exposes links, supersession, and conflicts separately. Temporal `StateIdentity` is restricted to configuration/preference/fact; do not pretend it establishes decision/reason identity. Existing relation kinds do not themselves implement the lab's hypothetical `because` relation or episode key. Lab strings and filters are conceptual stand-ins, not current API fields or actual authorization.

Recommendation: keep explicit association as a **client claim with provenance**, not independently verified fact; permit expansion only after an explicit future contract defines relation direction, grounding and review, preserving the original assertions and conflicting claims. A source URL or occurrence ID alone is insufficient. Abstain on ambiguous, stale, inaccessible, contradicted or missing inputs. Never auto-merge or promote derived candidates; preserve separate conflict/supersession semantics. This is a bounded negative, not authorization to implement expansion.

For legacy rows, absence of association metadata means no expansion; do not infer/backfill as truth. Any later migration or contract must separately specify client provenance, idempotency, privacy, deletion, conflict/change handling, scope checks, bounded fan-out, and review semantics. Two slot accounting may sacrifice discovery; production costs would include reference lookups, bounded expansion and validation, with measured latency and storage overhead before selection. No database or runtime design is settled here.

Next: independently collect a small consented real-client ingestion test with manually adjudicated source-grounded pairs, multiple episodes, changed decisions, hard negatives and blind labels. Measure extraction, incorrect/ambiguous declarations and abstention separately; evaluate discovery and expansion under equal budgets and real vectors. Resolve how source grounding can be reviewed and represented before implementing D; do not ship this lab validator as factual verification.
