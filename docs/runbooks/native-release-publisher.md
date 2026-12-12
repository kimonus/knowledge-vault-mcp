# Native candidate publication and consumer verification

This executable integration replaces the app/backup amd64 rebuild in the tag publisher.
It does not authorize running publication now. Existing accepted Linux runtime results remain
accepted; no new model download or Mac runtime acceptance is implied.

The operator first merges approved source through the protected-main process, runs the read-only
native rehearsal on that **exact main commit**, reviews its retained original graphs and assets,
and supplies the separately approved canonical `release_trust` policy. A historical PR source is
never relabeled as main. The expected annotated tag object and primary signing fingerprint must
be known before authorizing that release. Only the maintainer creates/pushes that signed tag.

## Explicit authority and prerequisites

The tag workflow refuses absent inputs. Repository secrets are `RELEASE_TRUST_POLICY`,
`RELEASE_ASSESSMENT`, `RELEASE_AUTHORIZATION`, `RELEASE_AUTHORIZATION_SIGNATURE`,
`RELEASE_ALLOWED_SIGNERS`, `RELEASE_TRUSTED_ROOT`, and `RELEASE_PUBLIC_KEYRING_BASE64`.
The last contains the base64 encoding of a public OpenPGP keyring, never a private key.
Set repository variable `RELEASE_ALLOWED_SIGNERS_DIGEST` to the independently approved SHA-256
of the exact allowed-signers file. It must contain one exact identity, `ssh-ed25519`, and its
raw public key without comments, options, wildcards or certificates.

The built-in GitHub Actions token reads Actions artifacts and the branch protection summary;
no separately provisioned context token is needed. The summary does not expose the strict
branch setting. Instead, publication requires every required check to have succeeded on the
exact current main commit, and rechecks main after reading the evidence. It also requires
the branch summary to report protection enabled and enforcement for everyone. No token or key
value belongs in source, evidence, command arguments, or logs.

`RELEASE_ASSESSMENT` contains complete individual decisions in the existing
[assessment schema](release-assessments.md). The agent never fills in acceptance for the owner.
The canonical authorization object has these exact fields:

```json
{
  "schema_version": 1,
  "source": "FULL_REVIEWED_MAIN_COMMIT",
  "tag": "vX.Y.Z",
  "policy_digest": "sha256:EXACT_POLICY_HASH",
  "candidate_manifest": "sha256:EXACT_MANIFEST_HASH",
  "destinations": ["ghcr.io/kimonus/knowledge-vault-mcp", "ghcr.io/kimonus/knowledge-vault-mcp-backup", "ghcr.io/kimonus/knowledge-vault-mcp-dashboard"],
  "release_scope": "approved-native-candidate-and-exact-source-chart-and-critical-free-dashboard",
  "assessment_digest": "sha256:EXACT_INDIVIDUAL_DECISIONS_HASH",
  "publication": "explicitly-authorized",
  "reviewed_on": "YYYY-MM-DD",
  "expires_on": "YYYY-MM-DD"
}
```

These are schema placeholders, not an accepted grant. Serialize with
`release_manifest.canonical`, review all individual decisions and exact subjects, then sign
the exact bytes with the independently approved Ed25519 operator key using SSH namespace
`knowledge-vault-release-authorization-v1`. The grant lasts at most seven calendar days;
individual risk decisions retain their own expiry and recheck requirements. A modified policy,
assessment, destination, source, tag or manifest invalidates the grant. Signing occurs in the
operator's own key store; no private authorizer key is installed in Actions.

## Executed gates and transport

The workflow downloads the four exact native artifact ZIPs from the approved run. It hashes
each complete ZIP against the authenticated GitHub artifact digest **before** extracting the
fixed allowlist; a digest warning cannot pass. It excludes traversal, links, duplicate names,
oversized expansion and foreign files. Original ZIPs remain available for independent revalidation
before effects. Their extracted file hashes, original report bytes and original index descriptors
must match the candidate; caller-editable receipts alone never prove producer authenticity. Every new
native producer emits a receipt binding source, tree, workflow and build-input hashes. The
publisher verifies those against Git objects. Historical artifacts without such receipts remain
valid historical acceptance evidence but do not satisfy this new publication contract.

Assembly preserves original OCI graph bytes, including SBOM/provenance attachments, and rebuilds
only the deterministic source distribution and inventories. The approved manifest digest and
each subject must match. Every exact child is rescanned before any registry write: fixable
HIGH/CRITICAL refuses, and the complete Critical identity set must equal the individually
approved, original scan-bound set. Changes require new review; no suppression is generated.

Authenticated API validation requires exact current protected main, required checks enforced for
everyone and successful on that exact commit, the annotated verified tag/source, exact successful rehearsal
run/attempt/workflow/source, and nonexpired native artifacts. Required checks must come from
GitHub Actions and match the configured protection app IDs. Main is rechecked after the API
reads. Local native-context BuildKit provenance may omit Git materials; the source association
is the authenticated exact-run/artifact chain plus reviewed immutable manifest, not an unsigned
builder declaration. A present contradictory Git material refuses.

The tag workflow signs exact release-subject and context statements with pinned Cosign 3.1.3.
Before mutation, the existing offline consumer policy verifies both signatures, exact certificate
identity/issuer/ref/source/trigger, pinned verifier/root/keyring, annotated tag signature and
exact main snapshot. On standard GitHub runners, the verifier uses a network namespace created
with non-interactive sudo and drops to the original non-root identity with no-new-privileges
before running any verifier. Other environments retain the unprivileged user/network namespace.
Unsupported isolation refuses rather than falling back to network access.

The registry client exchanges credentials only at fixed `ghcr.io/token` for the exact repository
scope. It uploads original blobs, then child/attachment manifests, then the original index, and
streams SHA-256 readback of every object. Upload redirects outside the repository refuse.
Read-only signed CDN redirects allow HTTPS GitHub/Azure storage hosts with **no bearer header**.
App and backup are distributed exclusively as immutable `image@sha256:...` references; this
path creates no mutable version, minor or latest image aliases. A corrupt existing digest
refuses; identical existing bytes are verified and reused.

The existing dashboard quality, signing, SBOM, frontend and chart gates remain. Dashboard
publication now exports and validates its original amd64 OCI graph, checks actual config source
revision/repository labels against the authenticated workflow source, and scans both the runtime
and exact image-extracted frontend CycloneDX inventory before any dashboard registry copy.
Every Critical, including unfixed findings, and every fixable High refuses this supplemental
scope; the native residual grant never silently accepts a new dashboard finding. Original graph
and source/config/SBOM bindings are rechecked immediately before digest-only promotion. Candidate
assets, package and their original `SHA256SUMS` bytes are copied into the release unchanged.
`RELEASE.SHA256SUMS` adds statements, chart and dashboard inventories without rewriting that
candidate inventory; its separate Sigstore bundle authenticates the outer asset set.

## Recovery and immutable conflicts

Registry operations record durable intent in a private, locked, allocation-bound local journal
before effects. A connection failure after upload may have persisted the object: retry the exact
candidate and inputs, verify remote bytes, reuse completed objects, and continue forward.
No registry deletion, changed digest overwrite, database rollback or tag rewriting occurs.
The workflow retains operation journals and statements even on failure. Archive these alongside
the original ZIPs/graphs using the existing retention procedure before Actions expiry.

Before the first Dashboard registry effect, the workflow uploads its exact prepared OCI archive
with source/policy/grant-scope-bound recovery metadata. An ambiguous registry acknowledgment
therefore resumes from those original graph bytes, with fresh source and vulnerability checks;
it never silently rebuilds a replacement graph. Sealed final-asset recovery omits that archive
because a complete asset seal already records successful graph publication, avoiding another
copy of image layers in the final-asset artifact.

GitHub asset publication creates a draft and never uses `--clobber`. On a retry it inventories
existing assets, refuses foreign/duplicate names, downloads and verifies each existing file,
uploads only missing files, reads them back, and publishes only a complete draft. Different
bytes at an existing asset name are an immutable conflict requiring operator investigation.
An already public release must have the complete identical asset inventory; it is never expanded
as an improvised repair. Preserve failed attempts and original authorized inputs.

A failed tag workflow can be rerun as another attempt of that **same workflow run**. Before any
GitHub release mutation, `release_recovery seal` has retained the original complete final asset
directory in a source/policy/grant-scope-bound recovery artifact. `release_recovery restore`
selects an authenticated earlier-attempt artifact, verifies its GitHub ZIP digest and exact
file inventory, and reuses the saved dashboard digest and original statement/signature/asset
bytes. It skips nondeterministic dashboard builds, SBOM generation and bundle signing when
those originals already exist. Recovery metadata stays outside the release asset inventory.
The final `release_recovery check` and asset publisher independently verify those saved bytes
before resuming missing uploads. Expired originals or a different source/scope refuse; never
delete the draft or regenerate replacement bytes as an improvised repair. A renewed operator
grant may extend dates for the identical scope; it cannot change subjects or decisions.
Recovery artifacts last seven days. An expired sealed artifact prevents fallback to a bare
Dashboard checkpoint. If an artifact was deleted, authenticated existing release assets also
prevent rebuilding. Recover the original bytes from the retained evidence disk instead; no
automatic deletion, overwrite or new risk acceptance is a recovery action.

## Consumer verification and installation

The distribution includes `scripts/ci` and its transitive local verifier modules, controller,
templates and Apple guides. Verify on a Linux host supporting the offline verifier's network
namespace, with separately provisioned policy, trusted roots/public keyring and local full Git
history for the tag. Run `python3 -m scripts.ci.release_trust --help` from the extracted verified
source distribution to inspect the exact inputs. The package is not itself a Git repository.
Downloaded roots/policy are evidence candidates, never automatically trusted anchors.

Verify the expected workflow signatures and exact-source policy, then the signed outer checksum
inventory, then every checksum before installation. Pin both app and backup indexes and verify
the selected child's SBOM/provenance subjects. For Mac installation, perform this offline trust
preflight on the verified Linux host before transfer, preserve those receipts, and follow the
[single physical acceptance procedure](apple-silicon-acceptance.md). The current namespace
verifier makes no Mac-native execution claim. Physical Mac acceptance remains required.
