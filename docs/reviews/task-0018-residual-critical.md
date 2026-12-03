# TASK-0018 final residual Critical assessment

Assessment date: 2026-12-03. No residual risk is accepted and no publication is authorized.
The machine-readable [individual proposals](../evidence/task0018/residual-critical-proposals.json)
retain all ten original final `413e984` findings, including exact child/config, platform,
installed version, scanner classification, scanner SHA-256 and canonical manifest digest.
They deliberately remain outside the authorization-bearing `release_assessment` review schema.
Every owner decision remains `PENDING`; this packet cannot satisfy the release gate.

The four matching `residual-*.json` files record hashes of selected files in the exact
retained native OCI children, the original dpkg records, and narrow binary byte observations.
The layers had already passed full graph verification under R-021. No new application image,
model download, engine execution or database run was needed. This is static reachability
analysis, with its limits preserved individually; it is not dynamic exploit testing.

| Finding | Children | Proposed disposition for operator |
| --- | --- | --- |
| CVE-2025-7458, libsqlite3-0 | app amd64/arm64; backup amd64/arm64 | Review bounded residual acceptance, or require replacement fixed children |
| CVE-2023-45853, zlib1g | app amd64/arm64; backup amd64/arm64 | Review non-applicable binary-package attribution; retain original scan result |
| CVE-2026-6653, libxml2 | backup amd64/arm64 | Review bounded residual acceptance, or require replacement fixed children |

[Debian's SQLite record](https://security-tracker.debian.org/tracker/CVE-2025-7458)
reports the inspected Bookworm version vulnerable, classifies it as a minor issue without
a DSA, and identifies crafted attacker-controlled SQL as the trigger. Both app children
include the Python SQLite extension; all four contain the library. First-party persistence
uses PostgreSQL and source inspection found no SQLite SQL interface. That reduces observed
exposure but cannot establish that every transitive dependency will avoid SQLite.

[Debian's zlib record](https://security-tracker.debian.org/tracker/CVE-2023-45853)
explains that Bookworm's binary packages do not build the affected contrib MiniZip code.
The retained filesystem inventory contains no MiniZip or pyminizip paths. This supports a
package-attribution disposition rather than an assertion that zlib itself is absent.
Unrelated statically bundled code would require separate evidence; the filename search
alone does not exclude it.

[Debian's libxml2 record](https://security-tracker.debian.org/tracker/CVE-2026-6653)
retains affected Bookworm status and postpones the fix as a minor issue. Both backup children
contain the implicated parser token. The backup script uses `pg_dump --format=custom`,
restic and fixed SQL through psql; source review found no XML parsing request. Indirect
library consumers and future invocation remain residual uncertainty, not proven absence.

The consolidated owner package contains ten individually selectable decisions: approve a
specific exact-bound disposition or require replacement images. For any acceptance, record
actual owner identity, rationale,
review date, expiry of at most 30 days, and recheck triggers in the existing review format;
do not copy proposals into an approved state automatically. Recheck on child/config/scan
changes, vendor fixes, new SQL/XML/MiniZip consumers and expiry. A source change requiring
new children invalidates these bindings; document-only source integration does not make
old image labels claim the new source.

Helper security is separate. Historical `c262018` helper receipts contain no original image
layers or scan. The updated native helper CI exports its exact Docker archive before owned
cleanup, scans that archive with pinned Trivy and Syft, validates config/architecture and
the existing zero-fixable HIGH/CRITICAL rule, and retains archive/report hashes together.
Those additions do not claim a scan until both native jobs actually execute and their
archives are retained on the persistent evidence disk. They do not constitute Mac acceptance.

Verification: narrow whiteout/opaque-directory and corrupted-child tests pass; all four
retained native children were inspected directly without extraction. Independent review
of root's R-021 verifier/runbook found no blocking defect for the stated local retention
threat model. It explicitly preserves the helper-layer gap and disk-loss limitation.
