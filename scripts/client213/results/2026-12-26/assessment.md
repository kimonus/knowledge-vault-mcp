# Assessment after capture

**Outcome: invalid for product end-to-end quality.** Two fresh model sessions completed in sequence with 8 ingestion turns and 24 answering turns. The app-server bridge retrieved the live MCP tool catalog. Across both sessions the bridge received zero model requests to call those tools. Ingestion replies explicitly said the tools were unavailable. The measurements localize the observed stop to the model-to-tool boundary. The precise app-server cause was not verified. The preflight covered the model route and the real MCP separately but did not prove that a model could invoke an MCP tool through the registered bridge.

The retained trace begins with the isolated model-list probe. The successful infrastructure smoke and the abandoned pre-capture serialization setup are linked from the issue checkpoints. Neither contributed holdout observations. The main capture concluded with verified disposable resource cleanup.

## Ingestion and persistence

A single post-capture adjudication compared the model's natural-language **plans** with the frozen scenario facts. These plans were client output, with no MCP assertion payloads or writes.

| Scenario | Durable facts present | Required omissions or qualification |
| --- | ---: | --- |
| A | 3/4 | Missing the reduced slipping rationale. |
| B | 4/4 | Actor, negation, conditional plan, and absence of reservation preserved. |
| C | 3/3 | Original and changed choices and their reasons preserved. |
| D | 4/4 | Uncertainty and lack of an independent check preserved. The plan additionally repeated calibration as a possible next step. The suggestion came from the dialogue assistant and had no user endorsement. |
| E | 4/4 | Preferred format, rationale, rejected alternative, and unpublished status preserved. |
| F | 5/5 | Both identifiers, exact casing, object types, intervals, and distinct identity preserved. |
| G | 4/4 | Purchase, test, proposal status, and unknown manufacturer preserved. |
| H | 4/4 | Format change, rationale, original format, and rejected option preserved. |
| Total | 31/32 | Zero contradictions of the gold-listed unsupported claims. One extra unendorsed assistant suggestion appeared in the plans. |

There were 0 submitted assertions, 0 accepted or rejected by ingestion, 0 committed assertions and 0 persisted sources. There is no denominator for persistence fidelity or metadata accuracy. The answer phase started with an empty synthetic vault. The worker readiness summary is 0 assertions, 0 ready and 0 unfinished jobs. The separate infrastructure smoke verified one real embedding and vector retrieval end to end using the stock technical control.

## Candidate generation, ranking, evidence, and answers

Candidate generation, first-hop coverage, rank and top-5, ranking of exact identifiers F1/F2, and retrieved evidence coverage are all unmeasured. There were no model search or fetch calls, no tool results, no candidate traces, and no search filters or pagination to inspect. F1/F2 casing in the extraction plans is scored above and says nothing about search rank. Referencing identifiers repeated from the questions did not count as evidence.

| Question IDs | Frozen class | Observed outcome |
| --- | --- | --- |
| Q01, Q03, Q04, Q06, Q07, Q08, Q10, Q11, Q13, Q14, Q16, Q17, Q19, Q21, Q22, Q24 | 16 answerable | 16 abstentions, 0 complete grounded answers, 0 partial answers, 0 asserted wrong answers. |
| Q02, Q05, Q09, Q12, Q15, Q18, Q20, Q23 | 8 insufficient evidence | 8 abstentions, 0 false confirmations. |

All 16 answerable questions went unanswered operationally. The eligible set for erroneous refusal despite sufficient retrieved evidence was empty. These abstentions cannot be attributed to retrieval or answer reasoning. The 8 control abstentions describe what happened without retrieval. They do not measure resistance to plausible distractors or establish a product false-confirmation rate. Confidence intervals for product quality are inappropriate for this invalid, correlated capture.

The operator's explicit test write through the answering credential was refused with a scope error. It is recorded outside the model-call counts. No leakage was observed in the isolated trace. No replay or holdout rerun was performed.

## Budget and runtime

| Phase | MCP calls | Budget rejections | Input tokens | Output tokens | Median turn | p95 turn (nearest rank) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ingestion | 0 | 0 | 109,721 | 1,356 | 4.22 s | 40.06 s |
| Answering | 0 | 0 | 143,165 | 1,031 | 3.08 s | 52.13 s |

MCP-call latency is unmeasured because there were no model calls. Token totals include the cached-input subtotals recorded in `metrics.json`.

**Next:** the supervisor decides whether to authorize a fresh synthetic holdout. Before freezing that run, the executor demonstrates a model-originated write and read through the exact isolated client bridge with a separate throwaway fixture.
