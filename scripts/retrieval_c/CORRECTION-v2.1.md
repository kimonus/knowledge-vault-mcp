# Stage C correction v2.1 — natural versus strict routing

Scope: lab only; base `5ad7ecdb37f4468a9084f2416fcdb02f38e988a4`. No
fixture, model, scoring, candidate budgets, canonical data, schema, runtime or
frozen result changes. The preceding v2 correction and original measured
density results retain their provenance.

## Grammar boundary

Natural conjunction cannot be distinguished reliably from an intended Boolean
AND when the surface form is lowercase "and". In this bounded experimental
grammar, only standalone uppercase `AND` is a strict conjunction marker by
itself. Ordinary lowercase/mixed-case conjunctions stay on the existing
natural path, with or without a question mark. There is no question-word,
fixture, label or language heuristic.

Standalone OR and NOT (any case), double quotes and unary minus still activate
strict parsing; reserved unsupported `|&!` still reject. Parentheses by
themselves remain natural punctuation as before. Once strict parsing is
activated, all three Boolean operators are normalized case-insensitively
(including lowercase AND), and malformed or unsupported expressions and mixed
protected-ID expressions reject without relaxed fallback. A natural question
containing an unquoted OR or NOT is thus still classified as explicit and may
reject: this pre-existing limitation is deliberate for v2.1. Use uppercase AND
to request hard conjunction without any other strict marker.

Examples: `fern and moss` is natural, `fern AND moss` is strict,
`fern and moss or pine` is strict, and `fern AND` rejects.
The SQL scope and channel guards in prototype.py are unchanged.

## Offline verification

Run from the repository root:

```sh
python3 -B -m unittest -v scripts.retrieval_c.test_correction_v2 scripts.retrieval_c.test_natural_routing
python3 -B -m scripts.retrieval_c.correction_v2 --report /tmp/correction-v2.json
```

The new test enumerates the real frozen fixture query generators: 200 natural
growth (same manifest at zero and maximum fixed density), 22 natural
independent, 8 natural public, 48 identifier cases, and 1 explicit exclusion.
The public literal fixture is read using AST only to avoid importing integration
dependencies. Separate unseen questions and valid/invalid explicit syntax are
tested, without labels passed to the parser.

Red: against original syntax.py Git blob
`d9182dde22b092374c3bee4a67e9b13c85737bd3` the new four test methods failed
with 45 errors (42 frozen English questions, 3 unseen punctuation questions)
and 3 failures (unseen conjunction without punctuation). Exit 1.
Green: all eight new and previous unittest methods pass; all 279 frozen query
cases pass the routing assertions. Exit 0.

The v2 offline audit reproduces all category counts, evidence hits, Wilson
intervals and literal row counts for the previously observed four arms.
The two cache SHA-256 values match those in the v2 observed artifact; an
offline cosine replay against the 16 public records reproduces forbidden
target rank 12. This is not SQL replay.

Verified SHA-256:
- syntax.py: `b9e742ed00d13f4caf2a4492ed2a05d6c800b2aa812543d5bd5ff5d4801459b1`
- test_natural_routing.py: `4640d8ca19af1dc3f6ef86c55f24c7f508007155e07e4333c44ef5b6d19a90b1`
- unchanged fixtures.py: `c4485884a4439a2dcc240340b7b120a598439e71cfc70466eddb44a638e973f6`
- unchanged independent_degraded.json: `57f61b54d33dc411edb9e48f9a8e2c68a25c6e867858fdca0714f9dc6c274cbb`
- unchanged correction-v2-observed.json: `be7e0ed8462a9c50f8bf2f7c1a8d5976ecd6de533e84f6694c1b5dab5129dded`

PostgreSQL and psycopg/SQLAlchemy are unavailable in this executor. SQL
scope, degraded/real-vector candidate membership, cost and timing cells from
v2 remain unexecuted; no new model inference or stage D. Routing tests verify
the parser boundary used by the experimental path, not SQL correctness.
