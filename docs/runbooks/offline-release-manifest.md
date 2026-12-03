# Offline release candidate statements

This optional preparation preserves the reviewed d593688 history and packet. The rehearsal reuses
existing pinned BuildKit and SBOM scanner images. The separate
[authorized native publisher](native-release-publisher.md) consumes these manifests and exact bytes;
this manifest command itself never publishes.
It neither publishes a release nor signs anything automatically. Its
candidate statement can bind operator-declared source and inspected bytes for independent review.
It cannot establish that those bytes were built from that source.

`scripts/ci/release_manifest.py` reuses the bounded OCI integrity/attestation validators. It rehashes
the complete referenced app and backup graph, checks runtime configuration architecture, requires
one amd64 and one arm64 child with both BuildKit predicates, and records the index, child,
configuration and individual SPDX/provenance statement digests. It inventories every regular file
in a separate asset directory, including any external CycloneDX reports, charts, source packages
and checksum files placed there. Unlisted or changed assets invalidate verification. Candidate
reports are ignored. It refuses final-component links, oversized reads, duplicate JSON keys and
noncanonical manifests; input directories and their ancestor components must be operator trusted.
Inputs must be quiescent throughout verification. This is a byte snapshot, not an immutable lock on
files afterwards: repeat verification immediately before any separately authorized use.

With existing assembled layouts and release assets, run from the source checkout:

```sh
python3 -m scripts.ci.release_manifest build FULL_SOURCE_SHA app-layout backup-layout assets candidate.json
python3 -m scripts.ci.release_manifest verify FULL_SOURCE_SHA app-layout backup-layout assets candidate.json \
  --expected-digest sha256:SEPARATELY_TRUSTED_MANIFEST_DIGEST
python3 -m scripts.ci.release_manifest plan FULL_SOURCE_SHA app-layout backup-layout assets candidate.json \
  --expected-digest sha256:SEPARATELY_TRUSTED_MANIFEST_DIGEST
```

Place `candidate.json` outside `assets`. The tool creates it exclusively and will not overwrite an
existing file. Supply both the exact source SHA and expected manifest digest from separately
reviewed evidence. A digest copied from the candidate itself establishes internal consistency
only. The manifest's `declared_source` remains an operator assertion; its trust flags explicitly
keep builder identity, source binding, native execution and publication authorization unverified.

An optional local operator signature can authenticate who vouched for these candidate bytes.
Use the existing pinned Cosign rehearsal for test signatures where available. For offline operator
statements only, the verifier also supports an SSH signature with the fixed namespace
`knowledge-vault-release-candidate-v1`. Supply an independently provisioned `allowed-signers`
file containing exactly one line: the expected identity, `ssh-ed25519`, and the trusted raw public
key. Keys with wildcard identities or certificates are not accepted. The key must come through
an independently trusted channel, with revocation/rotation checked by the operator.

Add all three verification inputs to `verify` or `plan`:

```sh
  --signature candidate.json.sig --allowed-signers trusted-allowed-signers \
  --identity operator@example.invalid
```

This operation verifies with local `/usr/bin/ssh-keygen`, a fixed namespace and sanitized
environment. It does not call an SSH server, registry, OIDC issuer, timestamp authority or
transparency service. Local ephemeral-key tests reject wrong keys, identities, namespaces,
unsigned input and modified bytes. They do not prove production identity or current trust-root
status. Optional SSH verification is not a replacement for the required release workflow keyless
identity, maintainer-signed source tags, trusted Sigstore roots, or authenticated provenance.

The `plan` output is inert JSON with `executable: false` and `publication_authorized: false`.
It records candidate index digests and outstanding review stages; it performs no registry or tag
operations. The separate production promotion implementation requires authorized registry execution,
exact-byte OCI copying and readback, per-child scan and residual advisory review, expected keyless
signature/subject verification, immutable-version conflict refusal, and safe partial promotion
recovery. A different existing version digest must never be overwritten; partial failures must
stop with preserved evidence and no automatic tag deletion or database rollback.

Observed native local-context BuildKit provenance contains no Git material and has an empty
builder ID. The publisher therefore establishes exact producer/source association through the
authenticated GitHub run/artifact ZIP chain, verified original descriptors, reviewed manifest and
signed release/context statements; it never upgrades an unsigned SLSA statement into a trusted
builder identity. This local manifest tool and its fixtures make no source-authentication,
macOS runtime, multi-platform publication or release-readiness claim by themselves.
