# Executable experimental Apple orchestration

The separate Desktop adapter now implements full service/model/TLS orchestration over the shared
durable lifecycle. Machine data transport, fresh restore, VM restart and owned cleanup are described
in [Machine data operations](apple-machine-data.md). The [single physical execution procedure](apple-physical-acceptance.md)
runs both engines and collects evidence. Physical Mac runtime acceptance remains **NOT RUN**.
The accepted Linux controller and its host predicates are unchanged; actual native helper execution
is retained separately, and Linux synthetic contracts confer no Mac acceptance.

## Common requirements and private journal

Actual execution needs separately authorized personal Apple Silicon hardware and the prerequisites
in the boundary runbook. Enroll the intended context/Machine using `apple.py` first. Use an existing
0700 operator-owned host state directory; do not re-enroll or overwrite a failed binding. Every
invocation also requires `--execute`; this is not authorization to access a corporate Mac or a host
outside the agreed physical test scope.

`apple-orchestrate.py` holds a private stable operation lock, records intent before effects and fences
every selected-engine effect against fresh host/engine/VM/store observation. Machine operations also
bind canonical guest home and numeric identity. Private journal files are 0600, atomically replaced
and directory-fsynced. Credential values and controller stdout never enter the journal or receipts.
An engine, Machine, store or guest-home change refuses recovery.

## Named Podman Machine

With a reviewed checkout and an existing named Machine already running:

```sh
python3 deploy/standalone/apple-orchestrate.py --engine podman-machine \
  --selection MACHINE_NAME --connection CONNECTION_NAME --state PRIVATE_STATE --execute \
  stage-source REPOSITORY_ROOT FULL_REVIEWED_SOURCE_SHA
python3 deploy/standalone/apple-orchestrate.py --engine podman-machine \
  --selection MACHINE_NAME --connection CONNECTION_NAME --state PRIVATE_STATE --execute \
  machine-controller init --app-image APP_REFERENCE_WITH_DIGEST \
  --backup-image BACKUP_REFERENCE_WITH_DIGEST --port 8443
```

Packaging reads fixed-prefix immutable Git blobs, never working files, host credentials or weights.
The 8 MiB / 256-file channel carries a regular-file archive plus exact inventory on named Machine
SSH stdin. The guest validates all bytes before allocation, writes fresh private files, fsyncs file/
directory entries and seals the source. It refuses traversal, links, duplicate/changed or extra files/
directories and incomplete allocations. Identical completed source transfer can replay idempotently;
partial allocations remain for diagnosis and are never overwritten.

The worker requires actual native non-root Linux ARM64 and bound UID/GID. Before dispatch it executes
the unchanged `podman-engine.py` guard and compares the rootless store identity, then invokes the
unchanged Linux controller inside that VM. Supported synthetic-profile actions: `init`, `start`,
`stop`, `status`, `verify`, `recreate`, `rotate-token`, `recover`, `backup`, `upgrade`. No arbitrary shell/controller option
is accepted. Native state/resource/scope checks still apply. Images must already exist; there is no
automatic model/image pull or alternative default connection.

Mutation dispatch has a durable unique guest intent and completion receipt. If SSH loses successful
completion acknowledgment, another mutation is refused. Status cannot clear uncertainty. Explicit
`machine-reconcile` succeeds only for the recorded completed dispatch and unchanged healthy native
configuration generation. Receipts bind allocation, dispatch ID, source and archive digest; a copied
receipt for another dispatch cannot clear uncertainty. Completion seals and receipts must remain
bounded regular, singly linked, operator-owned 0600 files. A dangling receipt link blocks dispatch.
An intent without completion, changed generation or failed native state
stays blocked for operator inspection and is never replayed. Full ambiguous-outcome operator recovery
needs a further reviewed protocol; this increment does not claim every native failure is recoverable.

### Allocation-owned Machine repository and upgrade transport

After successful native initialization, prepare only the fixed private guest repository for this
allocation using an **existing** operator-owned private password file (16–65536 bytes, matching the
native controller's minimum). This does not generate a credential or accept a remote repository URL:

```sh
python3 deploy/standalone/apple-orchestrate.py --engine podman-machine \
  --selection MACHINE_NAME --connection CONNECTION_NAME --state PRIVATE_STATE --execute \
  machine-repository --password-file EXISTING_PRIVATE_PASSWORD_FILE
python3 deploy/standalone/apple-orchestrate.py --engine podman-machine \
  --selection MACHINE_NAME --connection CONNECTION_NAME --state PRIVATE_STATE --execute \
  machine-controller backup --init-repository
python3 deploy/standalone/apple-orchestrate.py --engine podman-machine \
  --selection MACHINE_NAME --connection CONNECTION_NAME --state PRIVATE_STATE --execute \
  machine-controller upgrade --app-image NEW_APP_REFERENCE_WITH_DIGEST
```

The host sends the bounded password only on selected-Machine SSH stdin. The guest creates a fresh
0700 `repository` and 0600 `repository-password` beneath the already sealed allocation and fsyncs a
private identity seal. Completed identical preparation can replay without rewriting the password;
changed passwords, replacement directories, mode changes, links and partial allocations refuse.
Only the guest seal contains the password's checksum. Public completion receipts bind device/inode
identities, not password bytes or a password-derived checksum; host journals contain neither.

Backup and upgrade commands receive those fixed guest paths, never caller-selected paths. The
unchanged native controller handles quiescing, encryption, verified snapshot and acknowledged-write
upgrade recovery. `--init-repository` is explicit and native initialization refuses a nonempty
repository. Later backups omit that flag. Repository identity is rechecked before dispatch and in
completion/reconciliation snapshots; replacement or password drift blocks further mutation. A lost
acknowledgment is reconciled from the exact durable dispatch receipt rather than repeating backup or
upgrade. `recover` supplies the sealed repository paths when present, preserving the native
controller's existing pre-migration versus post-migration recovery rules.

The repository above is inside the same Machine and remains vulnerable to VM loss until it is
exported. `apple-machine.py` supplies verified streaming repository export/import, separately framed
existing passwords, existing verified model transfer, fresh-target restore and resumable restart and
cleanup. Exported repositories do not contain their passwords. See the Machine data runbook for
the exact CLI and recovery rules. Actual physical SSH/VM/native lifecycle execution remains NOT RUN.

## Docker Desktop non-root credential volumes

Build the helper only in an authorized image-testing phase. The correct context is `deploy/standalone`:

```sh
docker --context desktop-linux build --file deploy/standalone/Dockerfile.apple-handoff \
  --tag kv-apple-handoff:review deploy/standalone
docker --context desktop-linux image inspect kv-apple-handoff:review --format '{{.Id}}'
```

The Dockerfile-specific ignore file permits only recipe/helper source into the context. The image
uses the main image's pinned Python base and exact existing OpenSSL/PAM/zstd/zlib security floors.
It pre-owns empty directories for numeric UID/GID 10001, 999 and 101 at build time. Runtime helpers
use the corresponding non-root user, no capabilities/network, read-only root, bounded resources and
`--pull=never`; no runtime chown or host permission repair. Actual Linux and Desktop probes must
verify that empty-volume copy-up preserves ownership before acceptance.
Before reading secret input, the helper also observes a read-only Linux root and checks actual
kernel status for an active seccomp filter, no-new-privileges and zero effective capabilities.
These observations do not authenticate which seccomp policy the daemon selected; the physical
security gate must still verify the expected runtime-default profile and actual cgroup bounds.

Record reviewed source with Desktop `stage-source` and its separate enrolled state. Stage the six
existing private control files via bounded stdin:

```sh
python3 deploy/standalone/apple-orchestrate.py --engine docker-desktop \
  --selection desktop-linux --state PRIVATE_STATE --execute stage-desktop-credentials \
  --helper-image COMPLETE_LOCAL_SHA256_IMAGE_ID --credentials PRIVATE_CONTROL_DIRECTORY
```

Complete local config image IDs are accepted; registry publication is unnecessary. The selected
image must be native ARM64 and match the non-root helper entrypoint/label. Existing registry inputs
require immutable digests. Labels do not authenticate a producer; image trust remains independent.

Fresh volumes have exact allocation/owner labels, inspected before transfer. The non-root helper
refuses populated/incomplete volumes; an identical complete payload can replay only after verifying
every file's numeric owner, 0600 mode and bytes plus completion marker. No host secret bind mounts.
`desktop-reconcile` inspects exact planned names/labels after lost allocation acknowledgment and
refuses collisions. `desktop-cleanup` rechecks ownership, refuses any container consumers and removes
only exact owned volume names without force, prune or VM reset. A leftover helper after client timeout
is not stopped/removed by name; inspect its exact ID/image/labels under the physical cleanup procedure.

## Remaining gates

`apple-desktop.py --state PRIVATE_STATE --execute init` requires digest-pinned application, backup and
gateway references and a present native helper image. It creates private host credentials/TLS and
separate numeric-role guest volumes. `start`, `verify`, `recreate`, `rotate-token`, `upgrade`, `backup`,
`restore`, `recover`, `retention`, `cleanup` and `cleanup-host` use explicit Desktop selection and fresh
identity fences. Full mode verifies existing host model bytes and actual read-only guest mounts/bytes;
no model/image pull is allowed. Compose renders with every profile before selecting migration/runtime
actions. The adapter reuses the native migration marker, worker heartbeat and TLS client verification.

Cleanup records exact validated resource fingerprints before deletion and durable per-resource
intent/completion. It resumes after lost removal acknowledgments, supports partial initialization,
and refuses replacement resources or unrelated consumers. `cleanup-host` deletes only inventoried
private control inodes after engine cleanup; binding and cleanup receipts remain. Interrupted source
or credential transfers retain partial allocations and refuse unsafe adoption; use owned cleanup and
a fresh fixture where an incomplete credential volume cannot replay.

The executable physical runner performs actual commands/probes, including injected native lifecycle
failures, encrypted fresh-target restore, retention and peer/network denial. Its source must match
the staged exact commit. Completion remains pending independent review; receipts are not independent
physical proof. VM restart tests the same store/data and makes no physical power-loss claim.

Helper builds/scans/native execution use their separate exact-source evidence; mock
tests establish none of them. Require separately authorized physical Mac tests, actual
host/guest/LAN denial, CA/hostname/authenticated TLS/MCP, concurrent real-model lifecycle and interrupted
recovery/cleanup. Do not equate guest CLI success, TCP checks, Linux ARM64 or mock receipts with Mac
runtime acceptance. No model download is authorized here.

Physical Mac tests require separate operator authorization for the environment and exact operations.
