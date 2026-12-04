# Offline exact-byte promotion rehearsal

This command copies a verified candidate into a new private local content-addressed store.
It has no network transport, registry credentials, production mode or workflow integration.
The local references are rehearsal records, not published OCI tags. Rehearsal success proves
byte preservation and recovery behavior; it authenticates neither source nor release authority.

Use the complete app and backup OCI layouts, assets and canonical manifest produced by the
existing [candidate procedure](release-candidate.md). Obtain the expected manifest digest and
full source commit from the independently retained evidence, not from an unverified replacement
manifest. Inputs must remain unchanged, and the operator must trust all input/store ancestors.
The store must reside on an operator-controlled local filesystem supporting locks, atomic rename
and file/directory `fsync`; do not use a shared deployment directory or network filesystem.

```sh
python3 -m scripts.ci.release_promotion create-store /absolute/private/promotion-store
python3 -m scripts.ci.release_promotion rehearse FULL_SOURCE_SHA \
  app-layout backup-layout release-assets candidate-manifest.json \
  /absolute/private/promotion-store \
  --expected-digest sha256:EXPECTED_MANIFEST_HASH --version 1.2.3
```

Creation refuses an existing path. Store directories are private, owned and link-free; files
are private regular files. The store allocation, canonical path, owner, device and inode form
its identity. Only exact numeric versions are accepted. A store-wide nonblocking lock excludes
cooperating writers; this is not protection against a hostile process running as the same UID.

Before copying, the command re-verifies the externally supplied digest, exact source, complete
candidate manifest, both OCI graphs and all inventoried assets. It rejects conflicting existing
app, backup or asset-version references before any copy. It copies only reachable original OCI
index/manifest/config/layer bytes, original assets and the canonical manifest, without rebuilding,
rewriting an index or changing attachments. Each object is streamed, bounded, hashed, fsynced and
read back. An existing identical object/reference is reused; a corrupt object is never replaced.
The app and backup references are bound before the final asset-manifest reference.

The private `journals` directory retains a canonical plan bound to the exact candidate, source,
version and store identity. Durable intent precedes each object copy and reference binding.
A failure records its operation and an interrupted state when the filesystem remains writable;
a process kill may leave the preceding intent. Existing committed objects/references are retained.
Repeat the identical command against the same store to verify and reuse completed effects, finish
missing objects and bind remaining references. Do not edit the journal, overwrite conflicting
references, or change the store allocation as an improvised repair. Failed staging files can
remain after a process kill; they are never read as committed objects. Preserve the journal and
output with the candidate evidence. Local disk ownership alone does not make this evidence
authenticated or immutable against its operator.

The output always declares `mode: local-rehearsal`, `source_authenticated: false`,
`production_authorized: false` and `registry_contacted: false`. A complete journal is local
execution evidence only. The separate [authorized native publisher](native-release-publisher.md)
uses its own authenticated trust and registry gates; this local command never invokes it.
No tag, release, registry publication or deployment is authorized by these commands.

The production adapter must independently verify authenticated reviewed source and protected
main ancestry, the exact successful workflow/rehearsal identity, trusted signed release tag,
per-child scan and inventory binding, exact-child recovery, final-index/asset signatures and all
existing quality/dashboard/chart gates. Every residual Critical requires a separate authorized
assessment bound to the exact image/config, full scan digest and issue/package identity, with
owner, expiry, trigger/reachability evidence, vendor status and recheck condition. An unsigned
builder declaration, schema-valid assessment, mocked transport or local success cannot authorize
those decisions. The current module exposes no production path pending those reviewed gates.
