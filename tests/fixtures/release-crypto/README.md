These public conformance bytes were already present in the authorized local fixture
store `.tooling/kv-sigstore-fixture` before TASK-0018. The artifact SHA-256 is
`330a043220fa13e01d68a7db39c89e12b0c4c3b6a0346fe624b0903f1303b5b2`.
The bundle contains public certificates, a DSSE signature, SCT and transparency
evidence. The root is a custom test trust root. There are no private signing keys.

The certificate's deliberately public beacon identity belongs to conformance
testing and must never be accepted as a Knowledge Vault publisher. The rehearsal
explicitly checks that selecting the production publisher identity refuses it.
No assertion of production source authenticity follows from this fixture.

Run the real offline controls with an existing pinned local container image and
the independently hashed Cosign 3.1.3 binary:

```sh
python3 scripts/ci/rehearse_release_crypto.py \
  --cosign /absolute/path/to/cosign \
  --cosign-sha256 EXPECTED_BINARY_SHA256 \
  --sandbox-image sha256:EXISTING_LOCAL_IMAGE_CONFIG_SHA256
```

The script does not pull an image, download trust material, contact an identity or
signing service, publish a tag, or change the production verifier. Actual execution
and all eight controls are recorded in `docs/evidence/task0018/offline-crypto.json`.
User/network namespace creation is unavailable on this host; an explicitly selected
Docker container enforces offline execution. The production namespace verifier
continues to fail closed on unsupported hosts.
