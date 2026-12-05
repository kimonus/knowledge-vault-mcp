# Native producer signing prototype: disposition

**Disposition (2026-12-05):** Retire the unaccepted key-based native-producer prototype and
its one-off synthetic test branch. Do not use the prototype to authorize a release. This is a
decision about that experiment, not an acceptance of its security model or a release approval.
The existing [native publisher procedure](../runbooks/native-release-publisher.md) remains the
authority for release prerequisites and fails closed when its required inputs are absent.

The prototype proposed signing source, workflow, run, architecture and artifact-digest claims
with an encrypted key made available to a GitHub Actions environment. It did not establish or
verify the environment's protection policy, exclusive key custody, or a separately approved
trust anchor. A valid signature would establish possession of a key, not independently prove
that the claimed GitHub workflow produced the artifacts. The proposed artifact upload was not
approved as a private channel for unpublished release candidates. These unresolved boundaries
make the prototype unsuitable for integration or dispatch.

[Synthetic run 47497433712](https://github.com/kimonus/knowledge-vault-mcp/actions/runs/47497433712)
used disposable keys and offline Cosign signatures to test the verifier. Its recorded positive
case and negative cases included a wrong key, changed signature, substituted source or artifact,
and contradictory signed receipt. The wrapper ran with privileged setup on a disposable runner;
the result does not establish production key custody, artifact confidentiality, authenticated
producer identity, or unprivileged-host compatibility. A previous synthetic test also observed
an attempted transparency-log connection when offline signing was not configured explicitly;
its network namespace blocked the connection.

The experiment also contained an unaccepted read-only Apple engine preflight. It did not verify
the physical Mac lifecycle, model and image inputs, or identity enrollment, and was not integrated
into the maintained acceptance procedure. No Mac acceptance or release publication is implied.

Future producer-authentication work requires a separately reviewed design that binds the actual
producer and source to the candidate, establishes a protected and exclusive signing boundary,
and addresses evidence confidentiality. It must not infer those properties from a signature or
an environment name alone. Choose the trust anchor and any external resources only with the
appropriate operator authorization.
