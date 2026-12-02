# TASK-0018 native Linux helper mechanism CI

This separate gate builds only the Apple private-credential handoff helper and
executes synthetic Linux mechanisms on free GitHub-hosted public-repository
Ubuntu 24.04 amd64 and arm64 runners. It does not publish an image, download a
model, deploy an application, or establish Apple Silicon runtime acceptance.

The workflow checks out the exact event source commit with persisted credentials
disabled. The collector refuses other runner environments, private repositories,
architecture mismatches, ambient engine/TLS/context selectors, insufficient disk,
memory or CPU, and older Docker daemons before building. All Docker commands select
the local Unix socket explicitly. Docker 28 or newer supplies native BuildKit;
the helper-specific Dockerfile ignore allows only the Dockerfile and helper source
into the build context. No emulation, extra builder service, registry login,
OIDC credential, registry output, or publishing action is involved.

Three positive contracts verify empty-volume copy-up for UID/GID 10001, 999 and
101, private directory/file ownership and permissions, identical completed replay,
read-only root, actual seccomp filtering, no-new-privileges, zero effective
capabilities, and memory/PID bounds. Three negative contracts keep stdin open and
require refusal before any input when root is writable, no-new-privileges is
missing, or seccomp is unconfined. Payloads are synthetic markers only.

Every container is tracked by exact ID and checked against the image ID and both
task and random allocation labels. Cleanup rechecks the original engine identity
before each removal; volumes require matching allocation labels and no consumers;
the exact built image requires matching source/task/allocation labels and no
consumers. A mismatch fails closed and leaves the resource for inspection. Build
caches and pinned base layers are disposable runner data, not swept or pruned.
Cleanup reconciles the durable image ID even when the build client fails or times
out after export, the expected image ID differs, or initial image inspection fails.
An attempted build without a usable image ID cannot establish complete cleanup;
its evidence explicitly reports cleanup incomplete. Mocked subprocess-boundary
tests cover these failure paths, foreign allocation labels, a changed engine, and
an image with consumers. These tests do not execute Docker.

Outcomes, build logs, image/engine metadata, source SHA and allocation are uploaded
on both success and failure. The evidence reports cleanup failures separately and
marks Mac execution and acceptance as not run. A cancelled or terminated runner
can interrupt cleanup; this is bounded to the disposable hosted VM. No CI execution
has been performed as part of this source preparation.

This gate is a runtime mechanism check, not a replacement for the release image
SBOM, signature, provenance and vulnerability gates or independent review of
residual Critical advisories. Physical Apple Silicon acceptance still requires
the documented Docker Desktop and Podman Machine harnesses, private host/guest
transport, application/model/TLS integration, restart/reconnection and owned
cross-boundary cleanup evidence. Native Linux guards are unchanged.
