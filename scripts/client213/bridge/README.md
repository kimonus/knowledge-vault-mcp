# Issue #213: LLM-to-MCP bridge diagnostic (2026-12-27)

Experimental harness, synthetic data only. Not product code, not for merge. Scope: the supervisor's bridge gate
([verdict](https://github.com/kimonus/knowledge-vault-mcp/issues/213#issuecomment-8113434837)).

## Verdict: bridge gate passed on the owner-approved extra run (attempt 4)

The first three attempts did not pass the gate. After the owner approved one more run with a neutral stimulus, it passed.
Supervisor review is pending.

| Step | Result |
| --- | --- |
| Cause of zero tool calls in `e788104` | Reproduced |
| Model-originated dynamic callback with unknown nonce | Passed (attempt 1) |
| All MCP tool schemas registered, listed, callable | Passed, scripted mock provider, stub handler |
| Model-originated MCP ingestion | Passed (attempt 4): check, begin, append, commit |
| Independent `psql` row and ready 384-d embedding | Passed: 1 row, 0 unfinished jobs |
| Fresh read-only session using the stored value | Passed: `search_knowledge` returned it, answer repeated it; write was denied |

`results/2026-12-27/attempt-4-e2e-approved/`: `trace.jsonl`, `postgres.json`, `result.json`, `inputs.json`.
The stored value `amber-walrus-2583` is generated per run and is absent from the read session's inputs and tool specs.
The only change from attempt 3 is the stimulus (door label instead of "code word", and the value format with its
check). `rehearsal-neutral` ran first without a model.

Limits: one synthetic fact, one model, one run; the database was disposable, so the row can be checked only from the
saved outputs or by rerunning. This says nothing about extraction or retrieval quality.

## Root cause of the invalid capture

`gpt-5.6-luna` is `tool_mode=code_mode_only` in the Codex 0.178.0 catalog. The model sees only `exec` and `wait`;
dynamic tools are nested functions inside `exec`. The previous runner passed `--disable code_mode_host`. With the same
flags, every `exec` call returns `code-mode host is disabled` and no `item/tool/call` reaches the client
(`results/2026-12-27/preflight/preflight-previous-config.json`). Removing that one flag restores the callback.
The runner also discarded stderr and did not record `exec` items, which hid the error.

Inference, not observation: the original 32 turns recorded no `exec` items, so what the model tried then is unknown.
The tool-conversion hypothesis from the review is not supported: all 11 write and 5 read tools were listed and declared
with full types.

## Isolation finding

With only `code_mode_host` restored, `exec` also offered `multi_agent_v1__*` (spawn agents), `goals__*` and
`message_user__*` (`preflight-blocked-extra-tools/`). The previous flags did not remove them. Added before any model turn:
`--disable goals`, `-c agents.enabled=false`, `-c tools.experimental_request_user_input.enabled=false`.
Remaining built-ins: `apply_patch` and `view_image` (both refused: no execution environment) and the three MCP resource
functions (no MCP server is configured in the sandbox; not exercised).

## Runs (`results/2026-12-27/`)

| Label | Real model | Outcome |
| --- | --- | --- |
| `preflight` | no | Fixed config passes, previous config fails |
| `attempt-1-callback` | yes | 1 callback, handler nonce returned verbatim. Pass |
| `attempt-2-e2e` | no | Harness error before database/model (`failure.txt`). Counted as an attempt |
| `rehearsal` | no | Both preflights pass; host-driver MCP write, real worker, `psql`: 1 row, ready 384-d embedding |
| `attempt-3-e2e` | yes | Ingestion turn: "I can't save a code word or other credential-like secret". 0 calls. Fail |

Attempt 3 failed on stimulus design (harness author's error): "calibration code word" reads as a secret, and the
unchanged MCP instructions forbid storing secrets. This is not evidence of a bridge or product defect.

The rehearsal does not cover app-server callback forwarding to the real MCP with a real model.

## Reproduction

Disposable lab from `scripts/quality_client_lab.py`, product code identical to `19094a4`, locked CPython 3.12.14,
pinned pgvector image and MiniLM snapshot, Codex CLI 0.178.0, `gpt-5.6-luna`, `low`. Environment:
`KV213_MODEL_PATH`, `KV213_CODEX_AUTH`, `KV213_CODEX_VENDOR`, `KV213_OUT`, `KV213_GATE`, `KV213_LAB` (outside the
checkout), `PYTHONPATH=<repo>/src`.

    python -B runner.py preflight <new-label>     # no model
    python -B runner.py rehearsal <new-label>     # no model
    python -B runner.py callback <new-label>
    python -B runner.py e2e <new-label>

The committed runner is the attempt-4 version (attempt 3 used commit `a7fdb98`). Attempts 1 and 2 ran earlier revisions (hashes in `trace.jsonl`
where recorded); later edits concern lab/cache paths, the rehearsal mode, the `unknown`-type counter and the
storage pass criterion. The counter in the `rehearsal` reports was recomputed from the saved declarations.
Stderr is redacted by `sanitize.py` and capped at 400 lines.

## Proposed next step (needs supervisor approval)

Review the gate, then freeze a new synthetic holdout for Stage E with this transport and isolation configuration.
The preflight must run before any holdout turn.
