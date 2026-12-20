# Personal memory baseline · #183

This development benchmark measures separate stages. Never run it against an existing
database. The pytest integration fixture owns a disposable PostgreSQL 17 database and
clears its tables. No production service, model, schema or deployment changes are needed.

## Run

Run `uv run pytest tests/quality/test_memory_metrics.py` for offline checks. The integration
suite needs Docker and local model files. In an isolated Python 3.12 environment with the
project test dependencies and locally installed onnxruntime 1.32.0, tokenizers 0.22.1 and
numpy 2.5.5, run from the repository root

```sh
KV_MEMORY_RUN=1 KV_MEMORY_ONNX=/absolute/offline/model-directory \
KV_MEMORY_NOISE=5800 KV_MEMORY_REPORT=/tmp/kv183-synthetic.json \
python -m pytest -s tests/quality/test_memory_baseline.py tests/quality/test_memory_regressions.py
```

The ONNX directory must contain model.onnx and tokenizer.json from the multilingual MiniLM
fixture in issue #183. Verify the SHA-256 values before use. The diagnostic adapter uses
128 tokens, masked mean and L2 normalization. Without KV_MEMORY_ONNX the growth test uses
the installed sentence-transformers extra with the locally cached default model. Treat
provider changes as separate runs. Tests never download weights. The public reproduction
reports the ranks and flags known failures as xfail until #183 is fixed.

## Read the results

Ten device templates × four project scopes produce 40 cases. They are correlated.
A deterministic parser checks two assertions against gold per source for versions A and C.
B is an alternative. Contexts, topic labels, support edges and supersession are seeded through
the application's services. The same 40 intents run at 80 records, after 40 alternatives,
after 80 replacements and after adding 5,800 closely related catalogue notes. The last stage
has 6,000 records including 80 superseded. With 24,800 notes it has 25,000. Stable synthetic
IDs control tie breaks. Creation times are not frozen. Use the same database snapshot for
time-dependent comparisons.

Short and indirect variants target the full decision and rationale. The short query does
not express every detail, so interpret decision5 separately. Other final-stage inputs
include RU/EN/PL questions, exact IDs and absent IDs. Either record answers an identifier
lookup. A complete answer to a why-question requires both. Nonempty negative pages measure
candidate noise only. The wrapper captures both channel lists before calling unchanged RRF.
Each channel has depth 50 at limit 10. pool_complete uses their union, up to 100. MRR and
binary nDCG use depth 10. Local p95 includes service work and instrumentation, excludes MCP
and is exploratory. Count errors independently.

The scripted MCP reader uses the real authenticated transport, fixed queries and a known
template grammar with the device and scope supplied. It reads five records, then checks
whether the choice and its matching reason can both be recovered. An absent identifier
has an explicit string check. This control does not measure an autonomous assistant.
For an actual client use the project's client-evaluation protocol, with fresh sessions,
the same model, tools, context budget and prompt. Freeze source truth before extraction.
Score the first call and full session separately. Record omissions, distorted assertions,
availability after indexing, intent preservation, answer correctness, grounding, citations,
currentness, partial answers and justified refusal. Use memory_metrics.lifecycle separately
per answerability stratum. Unknown observations are excluded from that stage's denominator.

## Private lab and continuous regression

Keep cases, evidence IDs, labels, ranks, queries and source references in an operator-only
encrypted store outside Git, build artifacts and logs. Never copy a conversation to the
service for testing. Use opaque scenario keys and minimal consented source references.
A card has intent, queries (same slot meanings for all cases), groups (lists of equivalent
IDs per required fact, empty for no answer) and a regression flag. Run memory_private.replay
with a trusted local callback accepting query, limit and purpose, returning ordered IDs or
None on error. Keep exceptions and case-level output local. Only review fixed-schema
aggregates for sharing. Never infer absence solely from a search miss.

Grow from 20 pilot scenarios to 50, then 100–150 independent intents, sampling from
sources across domains and time. Separate the source-first sample from known-record probes.
Reserve unseen entities and families for one locked evaluation. Keep near-duplicates and
translations in the same split. Include mixed languages, partial evidence, conflicting
and expired facts, real unknowns and topics with many revisions. Add each confirmed incident
to the private regression suite with first failing version, symptom, expected evidence and
adjudication. Recheck after each change. Retire on source deletion. Only publish newly
authored synthetic analogues. Regression cases never count toward unseen acceptance.

## Experiments and provisional practical gates

Record immutable corpus and case manifests, provider/model hashes, budget, client and all
algorithm versions. memory_private.paired rejects changes to multiple factors or input
identity. A baseline copy must precede each single-factor comparison. Compare lexical
candidate generation, representation enriched with topics, context-based expansion, one-hop
support links, two-stage retrieval by discovered code, and ranking independently. Apply
the same access, status and time filters to expanded evidence. Hold candidate and token
budgets constant. Run combinations only after measuring each component.

Before blind evaluation lock the following proposed gates with the owner.

- At least 95% complete candidate pools, 90% complete top five for explicit questions,
  85% decision hits in top five for short queries, 100% exact ID top one.
- At most five percentage points loss from related growth, no superseded or excluded
  leakage, no mistaken promotion of proposals. For the public fixture require all eight
  positive forms in the first three.
- At least 95% required claims extracted faithfully, 99% indexed within the agreed window,
  90% grounded complete answers and at most 10% incorrect refusals. Require a one-sided
  95% upper bound of 2% for unsupported answers on negatives. Even zero failures needs
  149 independent negatives, beyond a small pilot. Add separate negative scenarios.
- Require a paired gain of ten percentage points on the short/indirect primary outcome
  with a positive lower 95% bound, or predeclare a ceiling adjustment. Bootstrap source
  families together. No more than two points loss overall or five per protected slice.
  Validate warmed p95 below 500 ms and within 1.2× control on the reference host.

The thresholds are proposals, not measured release guarantees. Do not tune against the
locked set or treat template replays as independent field observations.
