# TASK-0018 completion integration review

Reviews are independent model-agent source reviews with shared task context, not human or
blind reviews. Physical Apple runtime and production publication remain outside executed scope.

| Candidate | Independent source verdict | Targeted evidence |
| --- | --- | --- |
| Desktop and executable physical runner, `fa21a68` | Release agent and supervisor: accepted after remediation | 127 Apple tests, including 30 new tests and actual Compose 5.8.1 default/full rendering |
| Machine transfer/restore/reconnect/cleanup, `d76884c` | Supervisor: accepted after remediation | 117 focused tests, including adversarial transfer and lost-ack cleanup cases |
| Release integration, `d3d2380` | Security agent: accepted; exact core source hashes retained in `docs/evidence/task0018/release-source-review.json` | 215 focused tests before immutable Git package test; package test follows commit |
| Final asset and prepared-graph recovery | Apple agent: accepted after remediation | 18 recovery tests, including authenticated API selection and actual bounded ZIP extraction |
| TLS registry protocol controls | Security agent: accepted | Six actual loopback HTTPS tests; synthetic in-memory registry only |
| R-021 verifier and retention | Security agent: accepted for local artifact-expiry threat model | Original ZIP hashes/CRCs, full graphs/assets, persistent inventories; two mutation/link tests |
| Offline cryptography | Apple and release agents: accepted | Real Cosign 3.1.3 positive and seven negative controls; no production identity accepted |

The combined Apple tree passed 147 focused tests after integration. These overlapping suites
are separate results and must not be added together as a count of unique tests.

Material review findings were fixed before any physical or production execution:

- Desktop cleanup originally required an anchor already removed by a partial cleanup. It now
  records exact resource fingerprints and durable per-resource intent/completion, including
  lost replies. Partial initialization and private host-control cleanup are covered.
- Repository export originally co-exported the restic password. Export now contains encrypted
  repository bytes only; import requires a separately provisioned private password over framed
  SSH stdin. The password never enters exported archives or argument lists.
- Machine cleanup replay now verifies the original root device/inode and retained source-bound
  engine guard before deleting a partial allocation. Host transfer output has explicit byte and
  free-space bounds. Installed-source staging requires an external `SOURCE.json` digest pin.
- Release producer association now verifies authenticated original artifact ZIPs and exact
  extracted graph/report bytes. Caller-editable receipts alone cannot establish that association.
- Signed authority explicitly covers every destination and supplemental release scope.
  Dashboard runtime and image-extracted frontend scans precede its registry effects; native
  residual decisions cannot approve a different Dashboard finding.
- Dashboard source/config/scan and original index linkage are checked independently. Registry
  HEAD and GET negotiate both OCI media types, and every copied object is read back by digest.
- Prepared Dashboard graphs are uploaded for recovery before registry effects. Final original
  assets and inventory commit atomically and are retained before GitHub release mutations.
  Missing/expired sealed originals cannot fall back to nondeterministic replacement generation.
  Recovery CLI host, token source and configuration environment are fixed.

Initial material failures remain part of the record. Synthetic transfer tests caught repeated
manifest iteration in the tar stream. The actual Compose parser caught omission of the migration
profile in normalized rendering. The first complete TLS graph test incorrectly expected two
unreachable historical native entrypoint indexes; it now independently traverses the actual root
graph and still requires every reachable original byte, final-index ordering and replay without
writes. No production verifier assertion was weakened.

The four accepted native Linux real-model runtime targets and accepted native rehearsal/helper
execution remain accepted. Application source, runtime Dockerfiles, native controller, chart and
dependency locks have not changed in these workstreams; their runtime evidence remains applicable.
New helper scan/archive collection must actually execute before a helper security result is claimed.

All ten exact-bound residual Critical proposals remain PENDING. No reviewer accepted those risks.
Source approval is not physical Mac acceptance, authenticated production signing, a protected-main
rehearsal, registry publication, a release, a merge or deployment authorization.

Final complete regression and CI results are recorded in the consolidated completion handoff.

The first complete regression exposed the shared environment's stale installed package version
and an existing test that counted three tag-metadata producers. Verification now uses a fresh
isolated installation; the invariant test enforces unpublished OCI exports and digest-qualified
signing instead of the obsolete publisher count. CI ShellCheck also caught an unused release
variable, which was removed. These maintenance deltas were independently accepted by security.
GitGuardian reported filesystem metadata expressions and a fixed diagnostic as generic passwords;
the individual noncredential classifications are retained in the adjacent evidence packet. Its
external incident state remains pending operator classification; no rule or check was overridden.
