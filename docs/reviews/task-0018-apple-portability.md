# TASK-0018 Apple Silicon preparation

Base: application squash dd26669c8d85ddb593f7bc673fbfce247295af79. Baseline feasibility:
coordination 454863c3908ae6dd0e50c2759c7521539a0ad47d,
reviews/native-podman-real-model-2026-12-01/apple-silicon-feasibility.md.
The operator explicitly authorized preparation, implementation, local verification and free CI.
Physical Mac/corporate access, model downloads, paid infrastructure and publication remain outside
authorization. Native Linux platform acceptance was supplied by the operator, not inferred here.

Architecture: separate experimental Docker Desktop and Podman Machine adapters inspect explicit
contexts/connections and durable host/guest/store identities. Native Linux guard predicates remain
unchanged. Machine preflight runs the existing guard inside the selected VM; host success alone
cannot establish guest behavior. Private file-transfer, numeric credential/model mount, image
architecture, listener and cleanup contracts are independently callable and mocked in unit tests.
Independent review R2 found the model mount contract assumed `/models` instead of the accepted
full profile's `/models/{trusted manifest digest}` and omitted the separate manifest mount.
The contract now requires both exact read-only destinations and the mounted manifest digest;
profile-derived fixtures reject wrong digest paths, writable model/manifest mounts and misplaced
manifests for both API and worker. The accepted full profile and Linux controller are unchanged.
The physical harness creates a complete sixteen-gate plan and verifies sanitized receipt bytes,
while retaining PENDING INDEPENDENT REVIEW even for complete synthetic fixtures.

The runbook specifies private host/guest staging, checksum verification, exact numeric ownership,
read-only model/credential mounts, host and guest isolation, authenticated Mac TLS/MCP, separate LAN
peer denial, concurrent first use, interruption/recovery, VM restart/reconnection and ownership
cleanup. It includes physical personal hardware/environment prerequisites and authorization limits.

Mac runtime acceptance: NOT RUN. No Mac was accessed, VM created/restarted or model downloaded.
The adapter is read-only preflight plus reusable transfer/observation contracts. Complete Desktop
host orchestration and Machine staging/lifecycle orchestration are not implemented or accepted by
this preparation. A future adapter must not monkeypatch or relax the Linux controller's guard.

A separate model architect/tester/reviewer agent sent boundary guidance, then hit the account
usage limit before stable-candidate independent review. The primary implementing agent completed
the candidate and tests. Unit results are synthetic engineering evidence, not independent review
or hardware execution. Exact final local test/CI outcomes are sealed separately in coordination.

Next: independent reviewer assesses source/contracts, then the operator may separately authorize
a personal physical Apple Silicon environment for implementation validation and the sixteen-gate
acceptance harness. No release readiness or Mac support claim follows from these mocks.
