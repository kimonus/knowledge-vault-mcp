# #216: two-arm ingestion fidelity pilot

Frozen before any model turn. Synthetic data, disposable databases only. Scope and budget:
[supervisor review](https://github.com/kimonus/knowledge-vault-mcp/pull/218#issuecomment-8119385181),
[owner approval](https://github.com/kimonus/knowledge-vault-mcp/issues/216#issuecomment-8119791971).

- Arms, in this order: `baseline` = main `9aab70c1d5b1dbff2b5dcfdbcbe823b2d9d3d871`, `candidate` =
  PR #218 head `96d4ea735c6fe5403f9dc22ec15bc5cd6a0d05c3`. Both use the same virtualenv, `uv.lock`,
  model, settings, runner and inputs; each runs its own `src` (server instructions and tools).
- `gpt-5.6-luna`, reasoning `low`. One fresh thread per arm, three scenarios in fixed order, at most
  12 knowledge calls per scenario. No answering session. The flush skill is not loaded in either arm:
  only the MCP server instructions and tool descriptions are measured.
- Tools offered: `check_knowledge_candidates`, `begin_knowledge_flush`, `append_knowledge`,
  `commit_knowledge_flush`, `get_knowledge`. The artifact, search and assertion-check tools of the
  earlier #213 runs are left out to fit the budget; both arms are equal.
- Budget: 400000 input / 80000 uncached input / 4000 output tokens in total. Each arm gets exactly
  half; an unused remainder is not transferred. No real preflight or canary (a real-model bridge gate
  with this Codex version passed in #213); the preflight uses a scripted provider and costs nothing.
- Usage is reported after a request, when the next one may already be in flight. The runner therefore
  stops early enough for one unreported request to fit: input + 2 x (last request + 1500), uncached
  + 6000 and output + 400 against the arm share. A request in flight at a stop is not measured.
- Transport failure, missing usage, isolation failure or a combined cap: stop, no further arm.
  An arm reaching its own share ends that arm; the other arm still runs. One run per arm, no retry,
  no tuning, partial denominators reported.
- The client never sees `evaluator/`. Scoring is done after both captures by the executor, who is
  not blind to the arm. Three scenarios and one run per arm cannot establish product-wide quality
  or attribute a difference to the wording.
