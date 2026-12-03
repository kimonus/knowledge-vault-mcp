# Apple Silicon boundary preparation and physical acceptance

Executable guarded staging/lifecycle adapters are documented in
[experimental Apple orchestration](apple-orchestration.md). The
[automated physical procedure](apple-physical-acceptance.md) runs setup, both engine lifecycles,
failure/recovery/security probes and owned cleanup. Physical acceptance remains a separate gate.

Status: experimental preparation; Docker Desktop and Podman Machine runtime acceptance is
**NOT RUN**. The operator reported independent native Linux real-model acceptance for Docker
amd64/arm64 and rootless Podman amd64/arm64. That evidence does not establish host/VM integration
on macOS. No existing native Linux guard is changed by this package.

Baseline: coordination `454863c3908ae6dd0e50c2759c7521539a0ad47d`,
`reviews/native-podman-real-model-2026-12-01/apple-silicon-feasibility.md`. Free hosted Mac ARM64
runners are not the physical acceptance environment. This package runs mocked contracts on
Linux and provides a fail-closed read-only Mac preflight and an offline evidence harness.

## Prerequisites requiring separate operator authorization

Use a personally controlled physical Apple Silicon Mac, a native ARM64 terminal/Python 3.12+,
an existing selected runtime/VM and an authorized separate LAN peer. Corporate machines,
paid infrastructure, engine installation/settings changes and physical access are outside the
current execution authorization. Record OS, hardware, runtime/client/server/Compose versions,
VM provider, translation settings, CPU/memory allocation, free host/guest disk and numeric
host/guest identities. Plan initially for at least 8 GiB VM memory and measured build/model
headroom; this is a planning estimate, not an accepted minimum. Check capacity before each build.

Use a disposable private host directory (0700), temporary credentials (0600), no production
assertions and no existing credential files. Reuse an already provisioned, trusted model only
after a separately authorized transfer. No additional model download is authorized. Pin all
application/backup/database/gateway images by digest and inspect actual native ARM64 configs.

## Durable engine selection

Create an empty private state directory, then enroll once; never overwrite a failed or partial
binding. Every later preflight uses the same arguments without `--enroll`:

```sh
mkdir -m 700 "$HOME/kv-apple-fixture"
python3 deploy/standalone/apple.py --engine docker-desktop --selection desktop-linux \
  --state "$HOME/kv-apple-fixture" --enroll
# Separate fixture for the other path:
python3 deploy/standalone/apple.py --engine podman-machine --selection MACHINE_NAME \
  --connection CONNECTION_NAME --state "$HOME/kv-machine-fixture" --enroll
```

The Machine state directory must already exist and be 0700. Record only the returned identity,
versions and fixed observations in evidence. The binding contains private local paths: keep
that file private. Preflight rejects ambient Docker/Podman/architecture selectors, root or
translated processes, remote Desktop sockets, wrong VM connections, rootful guest execution,
unverified translation settings and mismatched guest/host Podman stores. It never switches a
default connection, starts a VM, pulls images or repairs permissions. Unsupported inspect
schemas fail closed; characterize the actual version before changing a schema adapter.

Desktop selection binds `desktop-linux`, its private local socket and Linux daemon ID.
Machine selection binds the named VM creation identity/config directory, explicit loopback SSH
connection/key, guest machine/store fingerprint and host/guest UID/GID. Its guest probe executes
the unchanged Linux Podman guard inside the VM, including cgroups, netavark, seccomp, private
socket and subordinate mappings. That guest success alone is not host integration proof.

## Separate integration paths

Docker Desktop: use the dedicated `apple-desktop.py` adapter around the explicit context.
Do not invoke the native Linux controller on Darwin or monkeypatch its host check. Desktop's
shared host files do not establish numeric container ownership. Stage newly generated private
files into fixture-owned guest volumes using a bounded stdin transfer, assign only the required
numeric service owner inside the guest, and mount each credential read-only. Verify modes and
readability inside each service as UID/GID 10001, 999 and 101. Do not chmod host secrets to 0644.
The adapter starts the complete Desktop lifecycle and checks observed guest numeric credential
ownership, cgroups, security controls and read-only model bytes. Those predicates still require
physical execution on the intended engine version.

Podman Machine: stage a complete checksum-verified source package in a new 0700 guest directory,
with generated control files transferred through explicit named Machine SSH stdin. Use
`transfer_archive`/`receive_archive` for bounded private control files (16 MiB/128 files), never
`tar -xf` on arbitrary input, host home sharing or a broad recursive chown. The receiver accepts
only fresh regular 0600 basenames, checks the entire archive and SHA-256 before allocation, and
never overwrites. Model/source packages use separate verified channels. Inside that selected VM,
run the unchanged Linux controller and lifecycle tests; bind every host operation to the named
Machine and every API operation to the verified connection. End-to-end transfer/orchestration
execution remains a physical gate; Python transfer contracts alone do not prove SSH behavior.

For both paths, `inspect_image` inspects existing immutable image references with explicit
selection and refuses non-ARM64 images. `model_mount_contract` reuses the established model
manifest verifier for every local file and requires the unchanged full profile's exact read-only
`/models/{trusted manifest digest}` model mount and separate read-only `/model-manifest.json`
manifest mount for API and worker, plus numeric private credential observations for all services.
For each service, record `destination`, `read_only`, `manifest_destination`,
`manifest_read_only` from selected-engine mount inspection and `manifest_sha256` from hashing
the mounted guest manifest; compare it to the independently pinned trusted digest. Repeat
manifest verification in the guest after transfer and after VM restart. Observations must come
from actual selected-engine inspection and independent in-container probes, not a hand-authored
success object. Keep model weights outside tool payloads and private control-file archives.

## Physical harness and required sequence

Use the automated physical procedure linked above for new execution. The older `apple-acceptance.py`
plan/verify commands below remain an offline receipt-format validator for historical evidence;
they do not execute the test sequence or establish runtime acceptance.

Pin the reviewed source SHA. Generate a plan using the identity returned by preflight:

```sh
python3 deploy/standalone/apple-acceptance.py plan FULL_SOURCE_SHA \
  docker-desktop BINDING_SHA256 > "$HOME/kv-apple-fixture/acceptance.json"
# Use podman-machine and its separate binding for the Machine path.
```

The plan starts with every gate NOT RUN. Complete each path separately, preserving sanitized,
bounded receipt files and their SHA-256 hashes. The sixteen named gates are mandatory; a skipped
or missing gate is refused. Record actual commands, exact source/images/model manifest, times,
counts, outcomes and fixture ownership. No raw tokens, key material, logs or assertions belong
in receipts. The harness verifies receipt completeness and byte integrity, never execution truth
or independent acceptance.

1. Capture native physical host/VM and explicit binding. Inspect rootless store/mappings where
   applicable, numeric private credentials and all model files/mounts. Run the existing native
   security assertions inside the guest: actual cgroup memory/pids, capabilities, seccomp,
   no-new-privileges and read-only filesystems.
2. Verify guest bridge denial from unrelated containers and loopback TLS/MCP forwarding to the
   Mac. Run preflight with `--tls-port PORT`: it checks the actual Mac listener and attempts every
   discovered non-loopback IPv4/IPv6 address. Independently test from the authorized LAN peer.
   TCP success does not prove TLS or MCP: validate the CA, hostname, authenticated tools/list,
   write/search/fetch, Host/Origin/scope refusals and anonymous denial through the Mac path.
3. Execute the accepted synthetic lifecycle/concurrency, credential rotation and interruption,
   acknowledged-write upgrade failure/rollback, fresh encrypted backup/restore and retention
   gates. Repeat with the already verified real model for offline concurrent first-use inference
   and search. Never substitute image-only inference for lifecycle evidence.
4. Stop/start the selected VM under explicit physical-test authorization, rerun preflight without
   enrollment and prove the same store and persisted assertions. Test disconnected forwarding,
   interrupted staging and lifecycle recovery. A changed identity or partial binding must refuse
   rather than create a replacement. Preserve failed staging for owned diagnosis. VM restart is
   not a physical power-loss durability claim.
5. Inventory exact fixture IDs, labels/allocation receipts and image references on host and guest.
   `cleanup_inventory` authorizes only an identical bound-engine ownership inventory. Reinspect
   immediately before removal, verify host directory ownership and guest path/instance receipts,
   remove only owned fixture resources, then verify unrelated resources survive. Never remove,
   reset or prune a shared VM/store. This module itself deletes nothing.

```sh
python3 deploy/standalone/apple-acceptance.py verify "$HOME/kv-apple-fixture/acceptance.json"
```

A successful result remains `PENDING INDEPENDENT REVIEW` and explicitly reports observations
unauthenticated. Seal each complete packet with the coordination handoff protocol at immutable
source/artifact commits. Reviewer assesses physical execution, failures, recovery, exposure and
cleanup evidence before recommending acceptance. Linux mocks, image builds and these receipt
checks confer no macOS support or release readiness.
