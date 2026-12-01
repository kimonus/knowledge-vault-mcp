# Native Linux rootless Podman lifecycle

Status: implementation and native amd64/arm64 verification candidate. Podman platform acceptance
requires actual native runtime evidence and independent review. The accepted Linux Docker
implementation remains the default. Podman Machine, macOS, rootful Podman and remote engines are
outside this runbook's verified scope.

## Required local environment

Use a native Linux amd64 or arm64 host as a non-root operator, with Podman 5.7 or later, netavark,
seccomp, cgroup v2 and delegated memory/process controllers. A version check alone is insufficient:
the CI contract also reads actual kernel limits and security state inside running services.
The standard free native CI candidates are Ubuntu 26.04 and Ubuntu 26.04 ARM64. Actual successful
job versions and outcomes, rather than those labels, determine the tested environment.

Install a Docker CLI with the Docker Compose plugin, version 2.24.4 or later, for the existing
`!override` Compose files. Compose is an explicit provider for Podman's compatibility API; it does
not select Docker as the engine. The controller uses native `podman --remote=false` for engine
operations, and explicitly binds Compose to the same rootless store's local Unix socket.
The Podman compose wrapper and an implicitly selected podman-compose provider are not used.

Start the same operator's socket with `systemctl --user start podman.socket`. The controller
requires an operator-owned private runtime directory, normally `/run/user/UID`, with its socket
at `podman/podman.sock`. It refuses ambient Docker/Podman remote/context selectors. Unset such
selectors deliberately; do not redirect them toward another host to satisfy a check. Native store,
machine, operator UID/GID, namespace mappings and socket/provider equivalence are bound to the
instance. Switching stores or namespace mappings requires a fresh instance, not config editing.

The disposable CI job configures netavark with slirp4netns and a systemd cgroup manager in a
job-private containers configuration. It does not change the development host or production
resources. An operator chooses their own local configuration and must establish equivalent
runtime evidence; a different network helper is not implicitly verified by this candidate.

## Create and operate a new instance

Provision the application, backup, pinned pgvector and gateway images into this operator's native
Podman store before initialization. Images must match host architecture and use immutable local
`sha256:` IDs or full registry digests. The controller does not build, pull or publish images.
Follow [the Docker lifecycle runbook](docker-standalone.md) for image pins, private state and
repository prerequisites, TLS trust, scoped credentials and lifecycle semantics, selecting Podman
only on creation:

```sh
python3 deploy/standalone/docker.py --state "$STATE" init --engine podman \
  --app-image "$APP_IMAGE" --backup-image "$BACKUP_IMAGE" --port 18443
python3 deploy/standalone/docker.py --state "$STATE" start
python3 deploy/standalone/docker.py --state "$STATE" verify
```

`STATE` must be a new path under an operator-controlled parent. Existing instances infer their
engine from durable configuration; legacy configurations continue to use Docker. Restore into
another new path with `restore --engine podman` and the existing explicit snapshot/repository/key
arguments. Never point Podman at an existing Docker state directory or adopt its volumes.
Cross-engine backup migration requires its own executed evidence; it is not inferred from the
two engines sharing the same backup format.

The same commands provide stop/start, forced recreation, scoped token rotation, guarded reembed,
encrypted backup, fresh-target restore, upgrade and interrupted-operation recovery. Database
migration is explicit and serialized. Writers are quiesced before the verified pre-upgrade
snapshot; the durable successful-migration boundary preserves acknowledged writes by recovering
forward. Do not manually roll back an interrupted database or edit the journal.

## Ownership and local-only security

The services retain fixed container UID/GID values: 10001 for application/worker/migration,
999 for PostgreSQL, and 101 for the TLS gateway. Their Podman-only namespace setting uses the
rootless parent mapping, not initial-host root. Only newly allocated credential storage is seeded
by a rootless namespace-root helper; service-readable files retain per-service 0600 ownership.
Repository helper jobs use keep-id and the operator's UID/GID so an existing private 0700 host
repository remains private and usable. No recursive `:U`, existing-path chown, permission widening
or caller-named volume adoption is a compatibility step.

Podman rejects Docker's explicit `uid=`/`gid=` tmpfs options. The Podman-only override uses its
`U` option exclusively on newly created in-memory tmpfs mounts, deriving ownership from the
container's fixed user while retaining the exact mode and size. PostgreSQL's socket directory,
gateway scratch directory and repository scratch retain their required owners and private modes.
This option is never attached to a host bind or persistent volume. The native tests inspect actual
tmpfs ownership; Docker retains its existing explicit ownership options.

Only authenticated TLS is published, explicitly on `127.0.0.1`. Database, origin API, worker and
metrics remain unpublished. Host/Origin validation, scopes, secret-safe logs, read-only service
roots, no-new-privileges, dropped capabilities, seccomp and resource limits remain mandatory.
Internal networking must prevent bypass and egress. The tests repeat unrelated-network negative
probes after frontend creation, restart, recreation, rotation and recovery; a successful first
network creation is not sufficient proof.
The Podman checks also inspect the actual host TCP listener and dial the host's non-loopback
addresses while requiring a loopback positive. A rootless bridge gateway alone does not prove
host-namespace local-only exposure.

The CI cleanup entrypoint is hosted-job-only. Before its first destructive action it verifies the
same rootless store, exact fixture inventories, original source-less anchor allocation requests,
native anonymous-volume identity and exclusive users. Unowned or ambiguous storage is refused.
It never prunes an engine. Do not bypass its hosted-runner guard for operator cleanup.

## Verification and limits

The Podman jobs reuse the accepted authenticated lifecycle/security/recovery assertions and add
native rootless kernel, UID/secret-mode and repeated network checks. Backup/restore and retention
run on the native engine. Synthetic embedding weights are generated with no network; inference
uses local read-only files and offline settings. No repeat real-model download is authorized.
Prior Docker real-model acceptance is not evidence of Podman real-model execution.

Record actual source SHA, host/engine/image architecture, engine/provider/network versions,
immutable image IDs, mapping and kernel evidence, test results and cleanup outcomes. A failed
runtime assertion stays failed; do not waive health checks, isolation or permissions for provider
compatibility. Physical power-loss rehearsal, unverified host environments, Podman Machine/macOS
and multi-platform publication/signing/provenance remain separate gates.
