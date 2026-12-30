# Issue #230: text-channel retrieval on a fixed synthetic set

`measure.py set.json out.json` with `KNOWLEDGE_VAULT_DATABASE_URL` pointing at an empty, disposable,
migrated PostgreSQL with pgvector, and `KNOWLEDGE_VAULT_ENVIRONMENT=test`. Embeddings are off.
`baseline.json` is the result on `main` at `c415319`.
