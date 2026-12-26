# Stage C #187 experimental retrieval (work in progress)

**Not production code.** No imports from the runtime, no migration, no deployment.
Use only owned synthetic data and a new loopback-only PG database named `kv_stage_c`.
The script rejects a nonempty assertion table and checks the named schema revision.
Never run it against an existing vault. The derived token projection is lab-only,
versioned and disposable. Delete the lab database to remove it.

Baseline main `e7a74fadb36ed05a8012cc6eb1d4ee7fcc31ac1a`, tree
`ea051e26d0e1132a8daee3f3dacaa644de224d0d`. See issue #187 and #183.

Prerequisites: pinned repository environment, NumPy, PostgreSQL 16/17 with pgvector,
synthetic caches from the owner's previously saved `vault-183-lab.tar.gz` and
`vault-183-stage-a-replay.tar.gz`; no real user data. The runner validates their hashes.
Run Alembic upgrade head against the disposable database, from repo root:

```sh
python -m scripts.retrieval_c.run --disposable --port <loopback-port> \
  --cache /path/cache.npz /path/additional-synthetic-vectors.npz \
  --report /path/stage-c.json --quick
```

Remove `--quick` for all 18 density/size snapshots. Create a fresh database for each run.
The historical scenario families are development controls, not blind evidence. New six
families are frozen but vectors unavailable; evaluate separately as lexical/degraded.
No cache misses are substituted with fake vectors. Query/record cache provenance, model
and tokenizer hashes are documented in #183 and the original archives. SQL-only timings
exclude inference and network; selected baseline checks call actual SearchService.

The prototype's supported-evidence proxy only asserts literal identifier matches, never
a semantic answer. Discovery candidates are not evidence of completion or identity.
No evidence expansion, no model changes. Experimental constraints and results still need
independent review; do not merge.

Run the separate constraints, metadata perturbation and manual multilingual control against
an independently created empty `kv_stage_c` database with the same arguments:

```sh
python -m scripts.retrieval_c.checks --disposable --port <loopback-port> \
  --cache /path/cache.npz /path/additional-synthetic-vectors.npz \
  --report /path/stage-c-checks.json
```

See [REPORT.md](REPORT.md) and aggregate result snapshots in `results/`. The density run
used the initial prototype (no explicit aliases were present in its fixtures). Subsequent
constraint fixes normalize explicit AND and accept a known topic alias snapshot; same-model
ready gating also protects cosine tie-breakers. The benchmark's natural and pure identifier
queries do not use mixed Boolean/ID syntax or other-model vectors.

For C1–C3 label/constraint corrections and exact verification limitations, see
[CORRECTION-v2.md](CORRECTION-v2.md). Original result JSON and report remain frozen.
