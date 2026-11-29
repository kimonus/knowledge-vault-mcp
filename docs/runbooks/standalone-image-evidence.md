# Standalone image compatibility evidence

## Native managed Docker CI

The managed workflow in `.github/workflows/standalone-docker.yml` runs the existing lifecycle
and current R-019 upgrade-boundary tests separately on amd64 and arm64. The arm64 entry is
included only for a public repository; private repositories retain the existing amd64 entry.
It uses the standard `ubuntu-24.04-arm` runner documented by
[GitHub](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#standard-github-hosted-runners-for-public-repositories).
No larger/paid runner, extra artifact upload, remote cache, registry write or release action
is added. Runner availability is established by each actual job; a queued/unavailable target
does not pass.

Before building, the job checks GitHub-hosted runner identity, Linux host architecture, runner
architecture and local Docker daemon architecture/context. It registers no emulator and refuses
a default-platform override or remote daemon. It builds both images for that same architecture,
checks application/backup/database/gateway image platforms, executes native CPU dependencies
and records wheel metadata. The pinned database/gateway indexes have both amd64 and arm64 children.
Provider-native runner identity plus those checks is execution evidence, not an independent
physical-machine inspection or proof based only on container `uname`.

The job creates random 384-dimensional weights without network access, then exercises authenticated
TLS/MCP lifecycle, persistence, token rotation, fresh restore, failed upgrades, forward recovery,
offline embedding, concurrent first use, negative reachability and content-free logs. It also runs
the existing backup/restore/retention smoke natively. Historical exact-r2 reproduction deliberately
skips without its explicit immutable fixture; current r3 recovery-boundary coverage runs.

`STANDALONE_NATIVE_EVIDENCE` in the job log records the actual checked-out source commit,
workflow SHA, architecture, immutable local image IDs, synthetic manifest hash and JUnit counts.
For PRs, the native job checks out the PR head explicitly; workflow SHA can identify the merge
ref, so the two fields must not be conflated. Results remain architecture-specific.
No assertion content, tokens, credentials, vectors or complete MCP payloads are included.

An always-run cleanup uses only records beneath the job's private test root. It verifies daemon
identity, exact project labels/IDs and exclusive volume/network/image users before any deletion.
Each volume is inspected and must match an anonymous allocation by a project-labelled anchor
whose name, image and destination match the durable fixture allocation intent. The anchor's
original mount request must omit a source; exclusive use alone never establishes ownership.
It refuses unrelated users/tags, never prunes, and cannot run as an operator cleanup command.
The hosted VM remains disposable if a cancelled/timed-out job cannot finish cleanup.

Passing synthetic-model native CI does not complete arm64 platform acceptance. A separately
provisioned/checksummed real-model run and independent review remain pending, along with physical
reachability/power-loss limits and the wider roadmap. No test/container downloads model weights.
Docker Desktop Apple Silicon, agreed Podman targets and multi-platform publication/signing/
provenance require their own evidence and authorization.

### One-time authorized native ARM64 real-model verification

`standalone-arm64-real-model.yml` is restricted to the opening of the same-repository
`ci/native-arm64-real-model` PR on a public repository, first attempt only, using the free
standard `ubuntu-24.04-arm` runner. Synchronizing or reopening the PR does not provision again.
The operator explicitly authorized this single provisioning run; a further run needs its own
authorization. The existing synthetic workflow remains the ordinary recurring gate.

Before pytest, the provisioning helper downloads only the 11 files in the trusted manifest for
`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, revision
`e8f8c211226b894fcb81acc59f3b34ba3efd5f42`. It verifies the exact manifest SHA-256
`fdfb71fba7bd2875811574e86e5a1ae0797db55816dbca1f6a9a8f6f3ce9c9cd` before network access,
checks every downloaded file, and reruns the existing full offline manifest verifier. The checked-in
manifest has one transport newline; removing it reproduces the original authorized manifest bytes.

A native non-root container with no network checks finite 384-dimensional CPU inference using
read-only local weights, offline environment settings and `local_files_only=True`. The unchanged
managed lifecycle/security/recovery tests and backup retention checks then run, followed by the
existing ownership-verified cleanup. No model, raw payloads or vectors are uploaded; logs contain
bounded metadata. Full ARM64 acceptance remains pending execution evidence and independent review.

## Operator-provisioned model smoke

This experimental smoke helps collect Phase 1 evidence. It does not establish deployment support,
release readiness, or native execution by itself. Run it only on an authorized isolated test host,
with separately provisioned application and backup images and an independently obtained local
384-dimensional model. Never use production secrets, volumes or knowledge. Check the Docker data
root capacity before building; the homelab shares its daemon with the live cluster. Do not prune or
stop unrelated resources. The script neither builds nor pulls images and does not publish anything.

For each target, record the source commit, host OS and physical CPU, Docker client and server
versions, daemon location, build command, image IDs and immutable registry/platform digests where
available, model repository/revision and independently verified file hashes, and test outcome.
Capture how native execution was established independently of container architecture reporting:
remote daemons, virtual machines, binfmt and emulators can make `uname` or image metadata misleading.
Record failures and emulated runs as such. Never use a corporate host without owner authorization.

Provision the model separately, confirm it is readable by UID 10001, and run with Docker (the
default):

```sh
sh scripts/ci/standalone_image_smoke.sh APP_IMAGE BACKUP_IMAGE /absolute/path/to/model
```

For Podman, use `KV_SMOKE_ENGINE=podman` before the same command. Only `docker` and `podman`
are accepted. The Podman path disables its additional read-only tmpfs mounts; the explicit
bounded `/tmp` mount is shared with the Docker test. Both modes are experimental.
See the [Apple Silicon Podman Machine image test](podman-macos-image-test.md) for setup and evidence.

The script resolves image IDs once, starts short-lived containers with network disabled, a
read-only root, dropped capabilities and no ports or credentials, and mounts only the model
read-only. The application has a writable, 128 MiB `/tmp` tmpfs (mode 1777), while its root stays
read-only; this allows non-root dependencies to create temporary files. It imports the pinned native
dependencies and performs CPU inference without network,
checking the 384-dimensional result. It also checks the backup image's `pg_dump` and `restic`
executables. It verifies the images' expected non-root defaults and effective identities. Output
gives image IDs, architecture reports and versions, but must be paired with
independent native-host proof and model provenance. Success does not test backup/restore, MCP,
packaging, platform reachability, image signatures, attestations or supply-chain release gates.

Complete Phase 1 only after native runs on both amd64 and arm64 and dependency/wheel inspection,
including the pinned torch and sentence-transformers distributions. Existing release scans,
signatures, provenance and SBOMs must continue to cover every published platform and manifest;
publication requires separate authorization. An unavailable architecture remains unverified.

The `CI` workflow's optional `native_images` dispatch input builds each image independently on
standard `ubuntu-24.04` and `ubuntu-24.04-arm` runners. It defaults to false and is only honored
for manual dispatches on a public repository. It checks runner, daemon and image
architecture and executes native dependencies with network disabled. Each image uses a separate
ephemeral runner to limit disk pressure; no model, artifact, cache or registry publication is
involved. The app check also mounts the bounded `/tmp` tmpfs. The opt-in dispatch runs only the native matrix, skipping the four ordinary CI jobs and
their artifact and cache operations; normal CI and dispatch without the input remain unchanged.
Native jobs are skipped if the event repository is private. Inspect the job logs and exact
commit before recording evidence; a skipped job is not evidence. The runner label and
architecture checks do not by themselves establish application or engine support, and the tensor
operation does not establish model inference. Provisioned model inference remains a separate gate.

The `CI` workflow also offers `multiarch_archives` as a separate, default-off manual input on a
public repository. Each of two standard x86 runners builds the actual application or backup image
as a **named**, local amd64/arm64 OCI archive with pinned BuildKit and SPDX scanner images. Build
inputs and the scanner may be fetched over the network; no image, cache, artifact or release is
published. To run the branch's workflow after it is available to the dispatcher:

```sh
gh workflow run ci.yml --ref BRANCH -f multiarch_archives=true
```

Select only one optional input. The check stages bounded archive metadata without extracting
arbitrary paths, resolves the nested candidate index and validates its child and BuildKit statement
digest/size links in a separate network namespace. Results establish only internal consistency
with the candidate digest taken from that archive; they do not authenticate an image, builder,
source, signature, or SBOM contents. GitHub's runner storage is limited: a disk, unsupported
producer format, scanner, or network-namespace failure is a failed rehearsal, not a passed gate.
The 8 MiB metadata blob cap is narrower than BuildKit's supported attestation size and must be
checked against real producer output. These builds may use emulation; native execution remains a
separate requirement. The release workflow and its actual producer are unchanged.
