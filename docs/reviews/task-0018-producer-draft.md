# Native producer draft: constraints and verification

Status: **not accepted**. The new workflow and standalone verifier do not alter the existing
publisher policy and must not be used to authorize release. They have not been independently
reviewed or tested with a real producer-issued signature. The old retained rehearsal artifacts
remain unauthenticated by a build-time signature.

The draft producer signs a statement containing the source, GitHub run and attempt, matrix
coordinates, and hashes of the exported archive and evidence. The verifier checks the expected
workflow certificate identity, issuer, source, ref and trigger with an independently supplied
trusted root and Cosign digest. It hashes the named files and refuses receipt or job-outcome
contradictions. The signed run number is a workflow assertion; the verifier does not independently
query GitHub's run API. It does not validate the OCI graph, decide protection or release status,
or establish platform acceptance. Those checks remain separate.

For this public repository, the proposed public Sigstore signing flow records a public
transparency-log entry. The current task prohibits publication, so do not dispatch the workflow
until a compatible signing/trust mechanism is independently reviewed and authorized within that
boundary. Disabling transparency verification is not a substitute. See
[Sigstore's security model](https://docs.sigstore.dev/about/security/) and
[GitHub's artifact-attestation model](https://docs.github.com/en/actions/concepts/security/artifact-attestations).

Local tests use a fake verifier and do not demonstrate cryptographic validity. The production
adapter requires a fixed Cosign and isolated user/network namespaces. Those prerequisites were not
available in the execution environment. A real, separately authorized positive and negative test
and independent security and implementation reviews remain required.
