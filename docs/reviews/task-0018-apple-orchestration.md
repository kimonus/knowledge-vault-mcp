# TASK-0018 Apple orchestration source increment

Base: a1b552e1556969964b5c2b26b418f651967fd5d5. This source increment continues the explicit
operator-authorized implementation. It does not confer macOS runtime acceptance or release
readiness. No physical Mac, VM, Docker daemon or model was accessed by this implementation agent.

## Implemented verticals

The separate host adapter persists a private allocation journal and stable operation lock,
fences each selected-engine effect against the enrolled host/VM/store and guest-home identity,
and requires explicit execution opt-in. The accepted Linux controller and Podman guard are
unchanged. No global selection switch, VM creation/reset/start/stop, image pull, prune or force
cleanup operation is introduced.

Named Machine staging reads only allowlisted immutable Git blobs, transfers a bounded regular-file
archive and exact inventory via selected Machine SSH stdin, validates every byte before allocation,
and writes/fsyncs a private guest source seal. Exact file/directory inventories and private modes
are checked on replay and before controller dispatch. The guest runs the unchanged native Linux
guard before a restricted synthetic-profile controller action.

Mutation dispatch writes a durable unique intent before execution. A successful dispatch writes a
completion receipt bound to allocation, dispatch ID, source, archive digest and actual native
configuration generation. A timeout/lost acknowledgment fences future mutation. Ordinary status
cannot clear uncertainty; reconciliation requires that exact completed receipt plus unchanged
healthy native state. Intent-only, wrong-dispatch, changed-generation or unhealthy outcomes remain
blocked for operator inspection, rather than replaying a potentially completed rotation.

Desktop credential staging creates fresh allocation-labeled numeric-user volumes, checks exact
owner/engine labels, and passes bounded credentials only on stdin to a pinned native helper. The
helper image pre-owns private empty directories for UID/GID 10001, 999 and 101 at build time.
Runtime helpers are non-root, network-none, cap-drop, read-only-root and resource-bounded; they
never chown host files or repair permissions. Before reading input, the helper observes Linux
read-only-root, active seccomp, no-new-privileges and zero effective capabilities. Policy identity
and actual cgroups still need native/runtime proof. Completed transfers replay only after private
mode/owner/content/marker checks. Recovery inventories exact planned owned volumes; cleanup refuses
consumers and removes only reverified exact owned volumes, without force or prune.

## Synthetic verification

The narrow orchestration plus existing boundary suite passed 75 tests. The broader focused suite
including native Podman guards, standalone packaging and repository consistency passed 118 tests.
Cases include selected
identity drift, non-root/stdin command contracts, owned volume recovery and cleanup refusal,
source inventory/digest/path/UID refusal, durable source replay, lost-ack mutation fencing,
non-clearing status, completed dispatch reconciliation, generation/health/dispatch/intent drift,
private seal permissions, dangling receipt links and unsafe/ambiguous kernel status.

Whole-repository Ruff lint and format passed; offline uv lock check resolved 127 packages.
Application Pyright using the shared configured venv passed with zero errors. The source secret
scan using unchanged repository rules passed with zero findings. No application/schema/contract
source or dependency pin changed.

## Explicitly unverified or unfinished

No helper container was built or executed here. Native helper build, vulnerability scanning,
actual copy-up numeric ownership, real kernel/cgroup checks, and app/backup/container regression
gates must run in an authorized disposable environment. Mocked status and syscall observations
are not runtime evidence. Helper recipe reuses the maintained application base and existing
OpenSSL/PAM/zstd/zlib security floors without claiming a fresh clean scan.

Full Desktop Compose/service/TLS/model orchestration, model-weight transfer, Machine backup/
upgrade/fresh-restore transport, complete owned guest cleanup, VM restart automation and an
executing sixteen-gate physical runner remain incomplete. Ambiguous guest intents without a
completion receipt deliberately require operator inspection; there is no invented unsafe repair
protocol. Actual host/guest/LAN denial, CA/hostname/authenticated Mac MCP, real-model concurrency,
VM/store restart/reconnect and physical recovery/cleanup acceptance remain NOT RUN.

No model download, physical/corporate access, paid infrastructure, credentials or token-permission
changes, repository security setting changes, merge, release/tag, registry publication or deployment
occurred. This agent did not commit or push source. Independent model source review and parent
coordination remain required before publication.

Next: parent obtains independent review of the frozen source, records exact candidate identity
and runs authorized native helper contracts; physical Mac testing needs separate operator scope.
# Executable completion review (TASK-0018 continuation)

Source review of the complete Desktop adapter and physical runner was performed independently by
the release workstream and supervisor. Verdict: **no remaining blocking source findings**. This is
source approval; physical macOS execution remains **NOT RUN** and neither engine is accepted on Mac.

The candidate implements selected Desktop service/model/TLS lifecycle, separate numeric credential
generations, shared native migration/forward recovery, encrypted fresh restore/retention, restartable
resource deletion and strict private host-control cleanup. The single physical runner exercises both
engine adapters, actual TLS/MCP negative/positive controls, source/artifact/correction-retry parity,
concurrent offline queries, observed kernel/cgroup/model controls, unrelated-bridge/interface/LAN
denial, exact VM reconnection, real process interruption, acknowledged-write migration failure and
fresh-target recovery. Machine transport/cleanup implementation is independently reviewed separately.

Material review findings were remediated together: persist exact cleanup fingerprints and
per-resource removal intentions before effects; resume lost deletion acknowledgments; clean partial
initialization without absent-field assumptions; preserve unrelated private host paths; render every
Compose profile so migration is present; refuse old staged source with new unsealed executable files;
check invalid bearers and both token overlap/retirement outcomes; verify stored artifact/source/
supersession/correction retry parity after restore; require an independently reachable positive control
on the actual Mac interface before peer denial and record effective peer/control socket observations.
Guest/native fault scripts remain confined to the acceptance process, without production fault flags.

Targeted validation: **127 passed** across `test_apple_desktop.py`, `test_apple_physical.py`,
`test_apple_boundary.py`, and `test_apple_orchestration.py`, including **30 new tests**. Ruff checks and
format validation pass for the new code/tests. Two tests execute the actual standalone Docker Compose
v5.8.1 parser over base and full-profile input and the generated Desktop JSON; no daemon or Mac is
involved. Verified parser SHA-256:
`cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359`.

The accepted Linux controller, helper source/Dockerfile, application domain, database and model bytes
are unchanged. Their accepted runtime evidence is reused only for those byte-identical inputs.
Synthetic transport contracts and parser tests establish no macOS runtime behavior. The final
combined candidate must pass the mandatory repository gates; physical procedure and authorizations
are in `docs/runbooks/apple-physical-acceptance.md`.

