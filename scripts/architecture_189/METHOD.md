# Architecture lab method

The [frozen protocol](https://github.com/kimonus/knowledge-vault-mcp/issues/189#issuecomment-7924981718)
defines the experiment. See the [architecture review](https://github.com/kimonus/knowledge-vault-mcp/issues/189#issuecomment-7925015253)
and the [Stage C acceptance](https://github.com/kimonus/knowledge-vault-mcp/issues/187#issuecomment-7914265410)
for the alternatives and the prior result.

## Input and retrieval

- Baseline `e7a74fadb36ed05a8012cc6eb1d4ee7fcc31ac1a`, tree
  `ea051e26d0e1132a8daee3f3dacaa644de224d0d`. The growth reconstruction uses the baseline's
  scenario templates and the fixture at `2c17d27deb231d7f8a8c9190e397fb81ea8f61f2` in
  [#188](https://github.com/kimonus/knowledge-vault-mcp/pull/188), fixture blob
  `dbaf6be15d92e67dbf1c01e79d8614eed3244922`. Nine densities from 0 to 145 per scope, with
  fixed and growing size, and 200 natural formulations per cell. Exact-route cases are outside
  this protocol. Assertions and queries have single exact-text keys in the two original synthetic
  MiniLM caches. A missing query vector is skipped and counted. A missing visible row vector
  makes the benchmark invalid. The independent probe uses the published SHA-256 sealed input,
  plain Unicode casefolded token counts and cosine, lexical only.
- Rows are admitted only with status `current` and sensitivity `normal`. This public fixture
  has one visible scope. Duplicate visible row IDs are rejected. Pair on a whole case-sensitive
  ASCII identifier containing at least one letter and digit, with optional internal period,
  hyphen, slash or underscore. For example, `XZ-12` matches only `XZ-12`. Repeated mentions
  in a row count once. Exactly two distinct visible rows may share an eligible identifier.
  Drop pairs if a member is in a three-or-more-row collision or has more than one candidate
  partner. Two co-mentions can still belong to separate contexts. Pairing is a disposable search
  projection over visible IDs and carries no identity, provenance or evidence assertion.
- A ranks original row cosine. B adds +0.05 to each row whose visible kind equals `decision`.
  C substitutes the maximum cosine within an eligible pair and then applies the same row prior.
  H substitutes cosine against the normalized sum of both unit member vectors and applies the
  same row prior. Singleton scores stay on the original cosine scale before the prior. A zero
  centroid has cosine zero and is counted. No query classification enters scoring. Every
  arm ranks the same visible rows by descending score and ascending row ID. Growth returns
  up to 50 original assertion slots, each pair member paying its own slot. Holdout returns up
  to 10 and peeks at rank 11 solely to detect a score tie crossing rank 10.
- Both density-145 regimes run three metadata conditions and two structural placebos. With
  missing kind, zero rows have the prior. The corrupted run removes kind from 35% of actual
  decisions and assigns decision kind to 15% of nondecisions, rounded to the nearest whole row.
  Seed 189 permutes one endpoint of the original pairs by a cyclic shift of a seeded shuffle
  while preserving every original endpoint's degree. For the degree placebo, keep the exact
  pairs and seed-shuffle all remaining visible rows, then pair adjacent rows. Every remaining
  visible competitor has degree one except an odd final row. These artificial pairs have no
  gold input or asserted relation.

## Metrics and screen

- Report candidate decision hit count, required-evidence row recall, any/every required row
  present in the candidate pool, decision@5 and both@5. Candidate metrics precede any downstream
  ranker and there is no fusion. Tabulate growth by domain and formulation, and compare the
  largest cells across controls. Raw slots are counted independently of hit counts. Report
  score ties at the cutoffs, paired and unpaired groups, row and centroid cosine counts, pair
  max reductions, rows ranked, vector bytes, build and ranking CPU/wall time and process peak
  RSS. Timings are local single-process Python/NumPy diagnostics and include full row sorting.
- For holdout, class and ordered required row IDs enter only grading. For a decision probe the
  two required IDs represent the decision and its reason. For a denial probe the one required
  ID is explicit negative evidence. Unknown and ambiguous probes have no required ID. They
  are listed separately with overlap counts and ranked candidates. Zero overlap, ambiguous
  evidence and explicit denials are different observations. There is no answering or
  abstention model. Complete@5 and complete@10 are reported for decision and denial, with
  per-query ranks and boundary ties.
- Screen C and H independently. At both largest-size regimes require at least 10 percentage
  points over the stronger flat arm in complete@50 on clean and degree-equalized inputs. Clean
  must beat shuffled in both regimes. Candidate decision discovery must at least match the
  stronger flat arm in every primary growth cell and every high-density metadata or equalized
  stress cell. Holdout complete@5 must at least match the stronger flat arm within each of
  decision and denial. Keep per-query outcomes and report losses even when aggregate counts
  match. Scope and slot violations invalidate a run. The maximum over A and B is evaluated per
  metric and cell. This is a shortlist screen on synthetic data.

## Reproduction

Python 3.12 and NumPy 2.3.5 were available for the local offline run. Supply the original
synthetic caches in order. The runner hashes them and the holdout before using them. The
protocol and its predecessor record their provenance. The caches are external inputs.

```bash
python -m unittest tests.quality.test_architecture_189 -v
uvx --from ruff==0.17.7 ruff format --check scripts/architecture_189 tests/quality/test_architecture_189.py
uvx --from ruff==0.17.7 ruff check scripts/architecture_189 tests/quality/test_architecture_189.py
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python -m scripts.architecture_189.run \
  --cache "$ORIGINAL_SYNTHETIC_CACHE" "$ADDITIONAL_SYNTHETIC_CACHE" \
  --holdout scripts/architecture_189/holdout189.json > measurements.json
```

The cache SHA-256 values are
`1565e9ae03c680530e0b064315ae9165498df8c8bf2a0d45cb93a9e9e96e0836` and
`259649342ad3a75e6cbe091cc845af6c67c3ee33ab1d154cd71031a401ac66ce`.
Holdout SHA-256 is `79217f1fc6bc64cbaab60b6f3b40e0409ce9d25bd897a7c2d103157e8be45c28`.
Repeat executions can vary in timing and RSS. The sorted measurement JSON contains counts;
compare those independently of the runtime fields.
