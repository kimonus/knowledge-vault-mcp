# Physical Apple Silicon acceptance procedure

Runtime status: **NOT RUN** on physical macOS. This is an executable procedure for later separately
authorized personal hardware, not an acceptance claim. Linux helper execution is separate evidence.
Use one native ARM64 Python 3.12+ terminal, existing Docker Desktop and an existing named rootless
Podman Machine. The procedure stops/starts both existing VMs, creates disposable containers,
encrypted backup repositories and fresh restore targets, injects process failures, and removes only
owned fixtures. Other workloads on either VM must be accounted for before authorization. It never
installs engines, resets a VM/store, pulls images or downloads a model.

Before authorizing execution, inspect both existing engines without enrollment or fixture creation:

```sh
python3 deploy/standalone/apple-preflight.py --machine MACHINE_NAME --connection ROOTLESS_CONNECTION
```

Substitute the existing named running Machine and its matching rootless connection. A successful
JSON result confirms only the existing host and engine identity predicates. It explicitly reports
that image/model inputs, identity enrollment and physical acceptance were not checked. The probe
uses the existing engine inspection and Machine SSH guard; it does not start or stop VMs, enroll
state, pull images or run the physical suite. A refusal is not an acceptance result.

Use a reviewed exact source candidate, or a separately verified extracted standalone distribution.
For an extracted distribution, supply `source-manifest-sha256` in the configuration: obtain the
`SOURCE.json` digest from the authenticated distribution inventory, rather than trusting a digest
computed from the unverified local file. All executed Desktop/physical source files must match the
staged commit inventory. The Machine transfer verifier and unchanged native Linux guard run inside
the selected VM. No ambient Docker/Podman/architecture selectors are allowed.

Before execution, provision all ARM64 application, backup, database, gateway and handoff images in
the intended engines and inspect their immutable identities. Use the same reviewed application and
backup candidates as accepted Linux testing; keep exact child and helper scan/SBOM evidence. Copy
the already trusted existing real-model snapshot and its pinned manifest onto the Mac under the
separately authorized physical transfer. The runner verifies every byte before staging; it does not
obtain weights. Check free disk, VM CPU/memory and headroom for two isolated model/restore allocations.
Require delegated cgroups/security features and the exact supported Compose syntax. Desktop must
provide the `docker desktop stop/start` CLI; Machine must provide Python 3.12+, native Podman,
the Compose provider and unchanged rootless prerequisites.

Prepare an existing 0700 private host parent; the four state paths below must be absent. Create an
empty 0700 Desktop repository and one 0600 restic password file of at least 16 bytes in that parent.
The password is reused only for this disposable fixture. Never place its value in configuration or
evidence. The Machine repository export excludes the password; import uses the existing private file
through a separately framed stdin channel. Keep the password in the operator-local secret store
while the retained encrypted export is required for recovery.

Save a 0600 JSON configuration under the same private parent. Replace every placeholder with the
reviewed actual value. Paths and references below are metadata; no credential belongs in this file.
The preconfigured SSH peer must be a separately authorized LAN machine with Python 3. The positive
control must be an existing reachable service on the **same Mac address** listed in `lan-addresses`
(for example an already enabled SSH service). This prevents an unreachable peer/host from producing
a false successful denial. The runner records peer hostname/UID and actual control socket endpoints.

```json
{
  "schema_version": 1,
  "source": "FULL_REVIEWED_40_CHARACTER_COMMIT",
  "lan-peer": "AUTHORIZED_SSH_ALIAS",
  "lan-addresses": ["ACTUAL_MAC_LAN_ADDRESS"],
  "lan-control": {"host": "ACTUAL_MAC_LAN_ADDRESS", "port": 22},
  "desktop": {
    "state": "/Users/OPERATOR/kv-fixture/desktop",
    "port": 18443,
    "app-image": "APPLICATION_REFERENCE_WITH_SHA256_DIGEST",
    "backup-image": "BACKUP_REFERENCE_WITH_SHA256_DIGEST",
    "gateway-image": "GATEWAY_REFERENCE_WITH_SHA256_DIGEST",
    "helper-image": "sha256:COMPLETE_REVIEWED_LOCAL_HELPER_IMAGE_ID",
    "model-dir": "/Users/OPERATOR/kv-fixture/trusted-model",
    "model-manifest": "/Users/OPERATOR/kv-fixture/trusted-model.json",
    "model-manifest-sha256": "TRUSTED_MANIFEST_SHA256",
    "repository": "/Users/OPERATOR/kv-fixture/desktop-repository",
    "password-file": "/Users/OPERATOR/kv-fixture/restic-password"
  },
  "machine": {
    "state": "/Users/OPERATOR/kv-fixture/machine",
    "selection": "NAMED_MACHINE",
    "connection": "EXACT_ROOTLESS_CONNECTION",
    "port": 19443,
    "app-image": "APPLICATION_REFERENCE_WITH_SHA256_DIGEST",
    "backup-image": "BACKUP_REFERENCE_WITH_SHA256_DIGEST",
    "gateway-image": "GATEWAY_REFERENCE_WITH_SHA256_DIGEST",
    "model-dir": "/Users/OPERATOR/kv-fixture/trusted-model",
    "model-manifest": "/Users/OPERATOR/kv-fixture/trusted-model.json",
    "model-manifest-sha256": "TRUSTED_MANIFEST_SHA256",
    "password-file": "/Users/OPERATOR/kv-fixture/restic-password"
  }
}
```

After authorization, run **one command** from that exact verified checkout/distribution:

```sh
python3 deploy/standalone/apple-physical.py /Users/OPERATOR/kv-fixture/physical.json \
  --evidence /Users/OPERATOR/kv-fixture/evidence \
  --execute-personal-physical-host
```

The runner enrolls fresh independent source/restore states, stages exact source and the already
verified model, performs explicit migrations and starts full offline services. Through the real Mac
loopback TLS route it checks CA/hostname, anonymous/invalid bearer/Host/Origin/admin-scope refusals,
MCP initialization/tools, write/read/search, artifact bytes, source metadata, supersession history and
correction-receipt retry parity. Two first API searches run concurrently after worker embedding.
It checks each actual service's kernel security, numeric private credentials, cgroups and read-only
model bytes, then probes denial from an unrelated bridge, all discovered host interfaces and the
independent LAN peer while the service is running.

For each engine it tests recreation/persistence, overlapping tokens then process-killed retirement
and recovery, successful upgrade, post-migration process-killed upgrade and forward recovery,
stop/start of the same VM and binding/store/model/data revalidation. A separately acknowledged write
precedes an injected migration failure; its exact recovery snapshot is restored into a fresh full
target. The corrected assertion, original/source, artifact and correction retry are checked there,
including the late acknowledged fixture. Encrypted repository check, actual retention pruning,
ownership-verified resource removal and private client-control cleanup complete the sequence.
Guest/rootless CLI success is not a substitute for these host TLS client calls.

`execution.json` records step times/status, exact command vectors, exit codes and output digests;
`host.json` pins source/configuration and physical host observations. Successful LAN steps include
peer/control socket observations. Subprocess payloads, logs, bearer values and private exception
messages are never copied into evidence. Temporary client tokens/certificates stay outside the
evidence directory and are removed only after successful owned cleanup. The encrypted Machine
repository export is retained with inventory/hash/snapshot IDs and no password. Binding/cleanup
receipts remain for audit. Preserve all failures alongside subsequent remediation evidence.

Failure stops further dependent effects and retains the private fixture and sanitized failure step;
it never silently deletes a failed operation or reruns a mutation. Inspect the recorded operation and
use the relevant explicit `recover`, `machine-reconcile`, restart replay, or exact owned cleanup.
Interrupted credential-volume staging that cannot replay requires owned cleanup and a fresh fixture.
Do not rerun the top-level command over existing states. Desktop cleanup persists a deletion plan
and resumes interrupted removals; Machine cleanup uses its sealed allocation tombstone. If a VM
identity/store changes, stop and preserve evidence rather than enrolling over it. Never reset/prune
the shared runtime. VM restart provides no physical power-loss claim.

A complete execution still reports **PENDING INDEPENDENT REVIEW**. An independent reviewer checks
the actual personal physical environment, pinned inputs, failed/recovered boundaries, encrypted
recovery parity, isolation and unrelated-resource survival before recommending platform acceptance.
