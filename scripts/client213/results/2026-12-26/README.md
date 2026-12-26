# Stage E blind client pilot — 2026-12-26

[Protocol and inputs at the immutable freeze](https://github.com/kimonus/knowledge-vault-mcp/tree/e77998cfc25e2a6d257f76f88604f8b6a8390371/scripts/client213).
[Preregistration and full guidance](https://github.com/kimonus/knowledge-vault-mcp/issues/213#issuecomment-8102362704).
[Input serialization correction before the first holdout turn](https://github.com/kimonus/knowledge-vault-mcp/issues/213#issuecomment-8102384977).

The product checkout was at `19094a4d9e6d552919ff8b75bcab2c0aebd59d6c`. Both phases used Codex app-server 0.178.0 with `gpt-5.6-luna` and low reasoning. The live test MCP initialized using the baseline's default guidance and a disposable database. The separate technical control used one assertion, observed no lexical matches, verified a vector hit with embeddings ready, and reset its database. It used no holdout inputs.

The host transmitted each dialogue or question to its designated process. The answering process had no mounted source, repository, gold or ingestion trace. Bubblewrap isolated the two process filesystems and network namespaces. The local gateway allowed model transport to `chatgpt.com:443`. The bridge used the real MCP adapter to discover tools and was prepared to forward model-requested calls with phase-scoped credentials. See the trace for observed calls.

## Reproduction files

- `capture.py` is the exact preregistered runner after the serialization correction. It uses two pinned Git checkouts and the baseline's disposable lab and verified offline model helpers.
- `environment.json` records runtime evidence. The operator-local model path is replaced with a placeholder.
- `trace.jsonl` contains synthetic client responses, model token accounting, evidence from MCP discovery, and any stage-specific tool attempts and results observed by the runner. It contains no local credentials or raw host logs.
- `metrics.py` derives counts and latencies from the trace. Run `python metrics.py` beside the trace to reproduce `metrics.json`.

Reproduce on a clean disposable runner with the command and settings in the preregistration. The temporary capture directory must be empty. App-server provider defaults do not establish deterministic token-level reproduction.
