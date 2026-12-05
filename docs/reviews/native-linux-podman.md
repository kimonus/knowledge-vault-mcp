# Native Linux Podman continuation

## 2026-12-01 independent synthetic acceptance and real-model continuation

The operator supplied the independent verdict: native Linux rootless Podman synthetic lifecycle
on amd64 and arm64 **ACCEPTED**, zero new blocking findings, no further remediation required.
Reviewer identity and original review timestamp were not supplied. This records the supplied
verdict; it is not a new independent review performed by the implementing model. The historical
pending statements below describe the earlier publication, before this verdict.

Application PR140 was already squash-merged at `b02615f78cdc2caa5c3538adb80ea11582bbb335` by
ChatGPT under explicit operator authorization. Its tree `87fbcc91be9846b53f988b00a61f0235b27d74ba`
is identical to reviewed head [`983b0696b3827deb273ba9eda110d4acf49bd59d`](https://github.com/kimonus/knowledge-vault-mcp/pull/140/commits/983b0696b3827deb273ba9eda110d4acf49bd59d).
All ten exact-SHA push workflows on protected
main succeeded, including quality, supply-chain, kubernetes and inspector. Coordination PR56
merged at `ecacf7b9629cd0239b9f6a363f6bcb9ae4200427`, retaining the reviewed history and tree.
The continuation's coordination packet records immutable-object and manifest verification.

The operator now authorizes one provisioning download of the previously accepted pinned real
embedding model per architecture on free standard GitHub-hosted native Linux Podman runners.
The new `.github/workflows/standalone-podman-real-model.yml` reuses the unchanged trusted
manifest and provisioning implementation accepted for Docker ARM64, verifies all files before
offline CPU inference, and runs the existing lifecycle, concurrency, TLS/MCP, embedding search,
rotation, upgrade recovery, backup/restore/retention, kernel, credential and exposure contracts.
Only the initial opening of the same-repository `ci/native-podman-real-model` PR at attempt 1
can execute the real-model jobs; push/synchronize/reopen/rerun cannot repeat provisioning.
Existing synthetic workflows and security thresholds are unchanged.

Real-model results and full Podman platform acceptance remain pending execution and independent
review. This continuation authorizes evidence/source publication, not additional merges,
releases, registry publication, production deployment, corporate access or paid infrastructure.
Apple Silicon work is a feasibility assessment only.

## Accepted Docker milestone and actual merges

The operator supplied the independent verdict on 2026-11-29: managed native Linux amd64 Docker
ACCEPTED; managed native Linux arm64 Docker including pinned real-model execution ACCEPTED;
R-020 CLOSED; zero remaining review findings. This records the supplied verdict and does not
represent a new independent review by the implementer. Original reviewer identity/timestamp
were not supplied in this continuation. All prior immutable handoffs and findings are retained.

The application squash merge is `35b9fec36e6619508ac1b4c0d2569913789a754b` (PR139), with tree
`211d7645462b7e37f662e7783a52ebe00472210b`, identical to reviewed
[`dbb8cca225b097021449e0c24e7cfe2c4330a615`](https://github.com/kimonus/knowledge-vault-mcp/pull/139/commits/dbb8cca225b097021449e0c24e7cfe2c4330a615). All nine
exact-SHA push workflows on protected main passed: 15 successful jobs, three expected optional
skips, including all four required checks. These results were observed after actual completion.

Coordination PR55 merged at `b25afc3e249f3ab967d6df0e8af046c7ff950cf5`, retaining reviewed
`87ae1bd51f3eaf871f8401d8ed811366955f3eec` by ancestry with an identical reviewed tree.
All 22 immutable handoff manifests on that durable coordination main verify against their pinned
Git objects, covering 1,749 artifact references. Mechanical integrity is not semantic review.
The next coordination packet records bounded Git/GitHub metadata and actual parent identities.

## New operator-authorized work

Native Linux rootless Podman on amd64/arm64 is the next authorized package. The accepted Docker
controller/journal, server, Kubernetes profile, TLS/authentication, schema and recovery contracts
remain the baseline. The implementation uses an explicit new-instance/restore backend selector,
native nonremote Podman operations, and a same-store explicitly selected Compose provider.
Docker defaults and legacy instance selection remain unchanged.

Specialized implementation and CI agents worked in separate worktrees. A separate model reviewer
assessed compatibility/security hazards and the integrated code. Its first scoped finding was
that an API socket service could drift to another store after initialization. The implementation
now revalidates the native fingerprint/provider store on every instance load and before Compose
operations; a negative regression requires refusal before command or env-file mutation. This
new-candidate review does not reopen an accepted Docker finding.

The [Podman runbook](../runbooks/podman-linux-standalone.md) defines candidate prerequisites and
the actual runtime gates. Minimum candidate versions are Podman 5.7 and Docker Compose 2.24.4.
The standard free native Ubuntu 26.04/26.04 ARM64 jobs use rootless netavark/slirp4netns, local
same-user sockets, cgroup v2 and synthetic offline models. Version/configuration checks alone do
not establish engine support. The existing lifecycle assertions are reused, with additional
kernel-limit, UID/credential-mode and order-sensitive unrelated-network probes. No real model
download is repeated or authorized for Podman.

## Verification state and limits

Native synthetic lifecycle verification passed on amd64 and arm64 at
`c170895ed43f2ed2bfef1d501960a8e986975421`, workflow
[46522276399](https://github.com/kimonus/knowledge-vault-mcp/actions/runs/46522276399).
Both Docker architecture jobs also passed at that exact head, including the shared strict
PostgreSQL socket-directory ownership/mode assertion. All required quality, supply-chain,
Kubernetes and inspector gates passed. Independent platform acceptance remains pending.

[Coordination Draft PR56](https://github.com/kimonus/knowledge-vault-coordination/pull/56)
preserves immutable execution metadata, bounded enforcement markers, failed attempts and
remediation deltas. The PostgreSQL entrypoint's final socket mode is 03775 on both engines;
initial tmpfs 0770 and private credential permissions remain unchanged. Podman-specific health
command quoting preserves the accepted readiness endpoint and timing. The temporary passive
diagnostic observer was retired after diagnosis; direct pytest retains all assertions.
A skipped historical reproduction is never represented as passed. Real-model Podman execution
and independent platform review remain unverified.

The entire initiative remains incomplete. Podman Machine/macOS, Docker Desktop Apple Silicon,
cross-engine restore, provisioned real-model Podman execution, remaining applicable criteria and
multi-platform publication/signing/provenance require their own evidence and authorization.
Physical power-loss rehearsal and unverified operator environments remain explicit limitations.
No merge, release, registry publication or production deployment is part of this continuation.

Next: verify final publication identities and obtain independent review of the pinned results.
