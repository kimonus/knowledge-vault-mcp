# Ingestion identity migration (0008)

## Design and compatibility

The existing normalized text hash stays byte-compatible (ADR 0011) for discovery and historical
preconditions. It is no longer globally unique. Rehashing legacy rows would neither recover lost
source identity nor preserve existing hash preconditions. Disabling dedup entirely would destroy
retry behavior. A composite of mutable metadata alone cannot identify independent equal-text
events; optional stable claim keys, exact original text, context/facet and temporal identity offer
explicit distinctions. Old clients can submit the old minimum shape; text-only matches are
reported as such, require readback, and do not increase epistemic confidence. Explicitly reviewed
`target_assertion_id` permits enrichment of an existing legacy row without assigning a claim key.
Without explicit binding, new sources, provenance and dates are rejected rather than guessed.
The old unscoped/one-context repeat remains a tentative duplicate receipt; it is not proof of
real-world identity. Structured temporal observations do not automatically adopt new current
legacy text-only rows.

The existing transaction locks are ordered by fingerprint and extended to explicit claim and
occurrence keys; the database enforces uniqueness of non-null claim keys and occurrence receipts.
An occurrence ID is an idempotency receipt, not a source verification claim; its digest is keyed
with the configured pepper and deletion cascades along with its assertion. Temporal evidence keeps the previous immutable key; legacy digests remain replayable,
while new receipts distinguish omitted fields from explicit defaults. Prior content, hashes, IDs and receipt
payloads are not rewritten. If identity cannot be distinguished, the caller must review scope;
no historical recovery is attempted. Sensitivity is a metadata classification, not a substitute
for read scope. An explicit revision-checked maintenance action can lower it.

Logical repeat enrichment versions the locked assertion along with its child evidence;
the existing parent trigger and an explicit increment agree on OLD+1. Replays do not
increment the revision or confirmation count. New flush temporal receipts carry reserved
storage-only diagnostics within the existing immutable JSON payload, excluded from its
original assertion digest and projection. Older receipts remain readable: replay compares
current metadata if historical diagnostics were not retained and always requests readback.
No additional migration or historical receipt rewrite is needed.

## Deployment (not authorized by B1)

1. Verify and restore-test a pre-upgrade backup. Ensure all writers are stopped; do not allow
   old and new application versions to share the writer database. Drain pending flushes using the
   old version, or deliberately abort and re-extract them; 0008 refuses open staged payloads
   because the earlier serializer did not retain field presence. Stop the worker and backup job.
2. Apply the migration Job using the matching immutable release; verify schema head 0008 and
   retained row counts, source counts, IDs, fingerprints and existing evidence counts. No reindex.
3. Start only matching new services; refresh hosted MCP schemas and ingestion skill. Verify the
   synthetic claim/occurrence retry, scoped identity, metadata/readback and temporal resolution
   contract against an isolated staging instance, not the personal vault. Monitor aggregate
   rejection reasons, error rate and commit latency. Do not log knowledge payloads.

## Rollback

Do not start a previous writer directly against schema 0008: its global scalar lookup and
metadata enrichment semantics are incompatible. Stop new writers first. Drain or abort staged batches before downgrade. Downgrade is
transactional and refuses if duplicate fingerprints, explicit claim keys, occurrence receipts,
or presence-aware correction or temporal receipts exist. For a clean migration with none of those additions, return to 0007 and verify legacy compatibility
before restarting the previous image. Otherwise restore a verified pre-upgrade backup into a new
isolated database and validate before switching; separately preserve post-upgrade changes and
review their reconciliation with owner authorization. A restore may lose post-upgrade writes;
never automatically delete/merge claims to force a downgrade. Keep old data and rollback decision
explicit. Pepper rotation can invalidate occurrence replay receipts; treat a mismatched receipt as
an explicit conflict rather than blindly replaying it.
