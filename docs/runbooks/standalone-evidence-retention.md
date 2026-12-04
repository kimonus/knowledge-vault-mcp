# Standalone evidence retention and recovery

R-021 (loss through GitHub Actions artifact expiration) is closed for the retained
`ad16ab7` and `413e984` native release executions and `c262018` helper receipts.
On 2026-12-03, both original sets of four native ZIPs and OCI export tarballs were
rehashed against the independently retained original artifact digests. ZIP CRCs,
both complete assembled OCI graphs (including every reachable layer, configuration,
SBOM and provenance attachment), canonical candidate manifests and exact asset
inventories were verified. No image was rebuilt, model downloaded or registry contacted.
The original historical candidate ZIP was moved out of sole temporary retention by
copying its 3,122,796 bytes into the existing persistent historical ZIP directory.
The original final candidate ZIP and both helper ZIPs also passed their recorded
SHA-256 and CRC checks. See [retention verification](../evidence/task0018/retention-verification.json)
and the complete per-file inventories beside it.

The retained directories are on the existing persistent `/mnt/data` filesystem:

| Inventory | Root relative to `/mnt/data/projects/personal-mcp/.tooling` |
| --- | --- |
| `retention-ad16.json` | `task0018-execution-20261202/ad16` |
| `retention-ad16-zips.json` | `task0018-execution-20261202/ad16-zips` |
| `retention-413.json` | `task0018-execution-20261203/413` |
| `retention-413-zips.json` | `task0018-execution-20261203/413-zips` |
| `retention-helper-c262.json` | `task0018-execution-20261203/helper-c262` |
| `retention-promotion-store.json` | `task0018-execution-20261202/promotion-rehearsal/store` |

These are retained evidence, not disposable caches. Do not remove them during
worktree, test-output or Docker image cleanup. Inventory verification reads all
bytes, refuses links, and rejects missing, additional or changed files:

```sh
python3 -m scripts.ci.evidence_retention verify \
  /mnt/data/projects/personal-mcp/.tooling/task0018-execution-20261203/413 \
  docs/evidence/task0018/retention-413.json
```

Repeat with each row when recovering or moving evidence; a normal development
iteration does not require rehashing these unchanged files. Preserve the reviewed
inventory as the expected input, rather than resealing changed bytes to pass.
The verifier prints counts and byte totals and never prints file contents.

For loss of an extracted layout, use the matching preserved original OCI export
with `scripts.ci.native_oci_layout` to stage a **new** layout, then assemble the two
native inputs with `scripts.ci.release_candidate`. Compare the resulting graph
and candidate digest with the preserved inventory and original canonical manifest;
never rebuild an image to replace missing historical evidence. Original native ZIPs
also retain tarballs and the raw scanner/SBOM/recovery outputs. Verify the archive
hash before using existing bounded staging tools; do not extract untrusted ZIPs
over existing evidence. The candidate ZIP holds assets and graph metadata; its
metadata alone cannot restore image layers.

Historical sanitized metadata, packages, reviews and source bundles are committed
in the existing coordination repository, whose Git object store is on
`/mnt/data/projects/knowledge-vault-coordination/.git`. Its immutable commit
`20b351fd227fe5cc41aaeed3d32c75741100d0d9` contains
`reviews/release-apple-integration-2026-12-03/`; earlier manifests retain the prior
execution and material failures. A temporary coordination worktree is not the
only copy of those objects. Recover that directory into a fresh private destination
from this commit if its temporary worktree is lost. Verify each handoff's listed
hashes before consuming recovered metadata. The four original source candidates
also remain in the application repository's Git object database and in retained
reconstructible source bundles.

The original helper CI exported ZIPs containing runtime receipts and image/engine
metadata, then performed owned image cleanup. Those original image layers were
never exported. Their preserved receipts prove the recorded Linux helper execution;
they do not provide a recoverable image or a security scan for a different build.
New helper scan evidence must retain its exact image export before cleanup.

Local retention survives GitHub expiry and a lost temporary worktree. It does not
survive loss of this disk and is not an independent backup or cryptographic publisher
authentication. No external storage, paid infrastructure or duplicate layer archive
has been introduced. Disk disaster redundancy remains an operator storage policy,
outside R-021's artifact-expiration closure.
