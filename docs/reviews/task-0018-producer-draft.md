# Native producer draft: constraints and verification

Status: **not accepted; do not dispatch**. The proposed key-based producer and verifier do not
authorize release or establish a production trust anchor. The existing publisher is not wired
to this draft. The historical retained artifacts have no build-time producer signature.

The signed statement includes repository, workflow path, source, ref, run, attempt, matrix
coordinates, and hashes of the exported archive and evidence. The verifier requires an
independently approved public-key digest, a pinned Cosign binary, the exact expected context,
subject bytes, and consistent source and job-outcome receipts. It runs in the existing isolated
offline verifier. Offline public-key verification deliberately omits transparency-log checks:
this key's identity and custody must instead be established independently. A signature proves
possession of that key, not that GitHub ran the claimed workflow. Source-tree/input hashes,
GitHub run identity and success, branch protection, authorized key custody, artifact graph,
and independent review require separate validation. The verifier always reports release
authorization and independent build review as false.

The prototype requires an encrypted signing key and password as environment secrets and a
protected `native-producer-signing` environment. **The workflow does not establish or check the
environment protection policy.** GitHub can create an unprotected environment automatically;
its name alone is no security boundary. A repository-level secret would permit other workflows
to obtain the key. A trusted key's availability to untrusted workflows, modified source, or
operator retrospective signing would defeat build-time producer authentication. Before any
deployment, independently establish a protected, exclusive signing boundary and obtain operator
approval for its existing or new trust anchor. Do not copy the owner's authorization key.

The repository is public; publishing unpublished candidate artifacts to its Actions artifacts
may disclose them. The draft's artifact upload has not been approved as a private evidence channel.
Do not run it for an unpublished candidate until that channel and its access controls are reviewed.
An empty Cosign signing configuration and network isolation are both required: a previous
synthetic test demonstrated that merely disabling the default signing config still attempted
to reach the public transparency log, although its network namespace blocked the connection.

Synthetic [run 47497433712](https://github.com/kimonus/knowledge-vault-mcp/actions/runs/47497433712)
tested verifier prototype `18b981e71c922d903c8c58767489697e888810c1` with disposable keys and
real offline Cosign signatures. It accepted the expected statement and rejected a different key,
changed signature, source substitution, changed artifact and a signed contradictory source
receipt. The wrapper ran from a privileged context on a disposable GitHub runner within an
outer network namespace. The runner's ordinary user could not execute the existing wrapper;
these tests do not prove production custody or unprivileged-host compatibility.

The implementation and its security model remain independently unreviewed. This document is a
constraint record, not an approval, security review, production trust policy, or release grant.
