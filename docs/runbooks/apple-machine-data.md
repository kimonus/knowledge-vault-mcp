# Named Apple Silicon Machine data and recovery

`deploy/standalone/apple-machine.py` extends the existing enrolled Machine and source allocation.
It is executable implementation; physical Mac execution remains NOT RUN. Use a separately
authorized personal native ARM64 Mac, existing rootless Machine/connection, locally available
immutable images and independently verified existing model files. It never downloads weights,
pulls images, allocates/deletes a VM, switches a default connection or resets engine storage.

Every command takes `--state PRIVATE_STATE --selection MACHINE --connection CONNECTION --execute`.
The host state must already be enrolled with `apple.py`, and `apple-orchestrate.py stage-source`
must have completed on that state. Use the same reviewed final source on host and guest.
Installed source distributions use their exact `SOURCE.json` inventory, with an explicit
`stage-source ... --source-manifest-sha256 HASH` supplied from the verified release inventory.
A locally recomputed digest establishes identity, not publisher authentication; complete the
consumer trust-policy verification first. A failed Git read never falls back to working files.

Stage a full profile before native initialization:

```sh
python3 deploy/standalone/apple-machine.py --state PRIVATE_STATE \
  --selection MACHINE --connection CONNECTION --execute stage-model \
  --model-dir VERIFIED_EXISTING_MODEL --model-manifest VERIFIED_EXISTING_MANIFEST \
  --model-manifest-sha256 TRUSTED_MANIFEST_SHA256
python3 deploy/standalone/apple-orchestrate.py --engine podman-machine \
  --state PRIVATE_STATE --selection MACHINE --connection CONNECTION --execute \
  machine-controller init --full-profile --app-image IMMUTABLE_APP \
  --backup-image IMMUTABLE_BACKUP --port 8443
```

The selected SSH channel streams tar data without an in-memory weight/archive copy. Both ends
verify the existing model contract. The receiver permits only regular inventoried files, bounds
file counts/total bytes, rejects links/path traversal/duplicates/hash changes, and writes private
fsynced files. An interrupted identical transfer can resume: sealed completed files cannot change,
while only an exact owned temporary sibling may be removed. A different inventory refuses.
The full-profile init uses these fixed guest paths and binds the manifest digest into native state.

After the existing sealed repository setup and successful native backup, export off the Machine:

```sh
python3 deploy/standalone/apple-machine.py --state SOURCE_STATE \
  --selection MACHINE --connection CONNECTION --execute export-repository \
  --destination FRESH_PRIVATE_EXPORT
```

Export holds the native lifecycle lock, checks the sealed repository and refuses active restic
locks. The private archive contains only encrypted repository files. Preserve the existing repository
password separately; it is never included in the export or its file inventory. The archive contains
no database plaintext or host credential mount. Its receipt
binds archive bytes and lists complete snapshot IDs from the repository. This listing alone is
not a restic integrity check: the preceding native backup performs `check --read-data`, and native
restore independently checks all encrypted data. All host files are 0600 under an allocation-sealed
0700 destination; stdout never contains passwords, tokens or controller output.

For fresh-target restore, create/enroll a separate host state and stage reviewed source into its
new guest allocation. Import and stage the same verified model before restoration:

```sh
python3 deploy/standalone/apple-machine.py --state FRESH_STATE \
  --selection MACHINE --connection CONNECTION --execute import-repository \
  --export PRIVATE_EXPORT --password-file EXISTING_PRIVATE_REPOSITORY_PASSWORD
# stage-model on FRESH_STATE as above
python3 deploy/standalone/apple-machine.py --state FRESH_STATE \
  --selection MACHINE --connection CONNECTION --execute restore \
  --snapshot COMPLETE_EXPORTED_SNAPSHOT_ID --app-image IMMUTABLE_APP \
  --backup-image IMMUTABLE_BACKUP --port 8444 --full-profile \
  --model-manifest-sha256 TRUSTED_MANIFEST_SHA256
```

The independently provisioned password is sent only in a bounded private SSH stdin header; it never
appears in argv, the exported archive or the host journal. The guest refuses passwords supplied by an
archive and compares private password bytes on identical import replay. Host export streaming has a
64 GiB wire bound and preserves at least 1 GiB of free filesystem space; an interrupted export can
replay only in its sealed owned destination. Completed export bytes are reused, never overwritten.

Only a target without native instance state accepts data staging. Native restore allocates fresh
volumes, restores the exact snapshot and receipt HMAC key, generates new device/database/TLS
credentials, and verifies TLS/worker readiness. A repeated healthy identical restore verifies the
same snapshot/configuration; a partially initialized restore is preserved and requires another
fresh allocation, following the accepted native controller's data-preservation rule. It never
rolls a possibly exposed target back or overwrites it. Imported storage remains sealed for later
native backup/upgrade/recovery; it is not silently adopted as an unverified caller-selected path.

`credentials --destination FRESH_PRIVATE_CLIENT_DIRECTORY` writes only `device-token` and
`tls-cert.pem` for the physical host's authenticated TLS client. It excludes database passwords,
the TLS private key and HMAC pepper. Identical replay verifies existing client bytes; changed
files refuse. Keep these files outside source/evidence packets and remove them during owned host
acceptance cleanup.

`restart` journals stop/start intent before VM effects. A connection loss after stop can be resumed
with the same command: it checks the original Machine creation/configuration/SSH identity before
starting it and rechecks the complete rootless engine/store/guest binding afterwards. It then
starts or recovers the native runtime and performs native verification. Unexpected identity or
transitional VM state refuses. This is orderly VM restart/reconnection, not physical power-loss
evidence. The physical runner must independently measure TLS, writes/search and security after it.

`cleanup` captures a durable exact-ID resource plan, including journaled anchor creates whose
acknowledgment was lost. It verifies container ownership before stopping/removing by full ID,
verifies anonymous volume identity and absence of consumers, and removes only the owned empty
network. It uses no force, prune or shared-image removal. After resource cleanup it seals a
terminal allocation tombstone bound to the root's device/inode and removes only the verified
operator-owned guest file tree. Resume checks the unchanged engine through a separately retained,
source-pinned guard and refuses a replacement allocation directory.
Interrupted cleanup resumes the original plan; changed ownership refuses. Host state/evidence
and explicitly exported credentials/repositories remain operator-owned artifacts, not disposable
guest resources. The acceptance runner handles its own exact host allocation cleanup separately.

`retention` uses the sealed local repository and rootless non-root backup helper with no network,
read-only root, no capabilities, bounded scratch and a password delivered only on stdin. It verifies
that more than one snapshot existed, prunes to the last snapshot and executes `check --read-data`;
its response contains only counts and an inventory hash. Run only on the synthetic acceptance
repository when pruning is part of the authorized procedure.

`machine-extra.json` records private intent on the host. A pending action blocks ordinary native
mutations; repeat the identical extension command to resume. Partial source, missing native config,
foreign resources or ambiguous restore state remain preserved for diagnosis rather than being
guessed healthy. Do not edit journals to bypass these guards. Targeted Linux tests exercise binary
transfer/replay/refusal and fake-runner restart control flow; they do not prove physical Mac behavior.
