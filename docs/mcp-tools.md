# MCP tool reference

The separate [HTTP inspection API](http-inspection.md) introduces no MCP tools or schema changes.
Dedicated inspection principals are refused at MCP authentication and on ordinary HTTP routes;
retain separate ordinary scoped credentials for MCP clients. Inspection's all-status enumeration
must not be confused with existing ranked `search_knowledge` pagination or its usage accounting.

## Constructing valid assertion metadata

Before opening a flush, `check_knowledge_assertions` can validate a bounded part without staging
assertions. It requires write scope and returns `valid` and `rejected` with item indexes, reasons
and safe top-level fields. Database-dependent checks still occur at commit. This optional MCP-only
tool uses the configured part limit. The shared append and commit responses retain `code` and
`message` and add `reason` and `field` (null if no known field).

Start with `content`, `kind` and `origin`; optional metadata must be source-supported. Known
provenance kinds require actual locators; omit provenance or use `kind=unknown` if none was
supplied. Never invent a URL or conversation ID. `verified` requires `last_verified_at` and
sources or known provenance. Artifact locators must also occur in `artifact_ids`. Ordinary decisions/procedures/rejected options
retain their content/rationale without a `temporal` wrapper. Observed configuration, preference
and fact state must use the matching assertion kind; identity components use lowercase ASCII.

`status=current` means active evidence, not verified truth. Two active conflicting source reports
stay current with `evidence_state=reported`; the resolver classifies their conflict. Disputed or
uncertain evidence is intentionally unreliable for resolution. An old observation timestamp
alone does not imply `temporal_role=historical`; that role requires `temporal.mode=historical`.
Usage-report event IDs are UUIDs. MCP initialization and input-schema descriptions explain these
existing rules; per-item validation, secret rejection and persistence semantics are unchanged.

## Temporal state (additive)

`attach_reviewed_temporal_evidence(request)` requires admin scope. HTTP equivalent:
`POST /api/v1/state/evidence/attach`. The request contains `assertion_id`,
`expected_content_hash` (the target's existing SHA-256 content hash) and a complete validated
`evidence` assertion payload. Its content, kind, origin and status must match the target; the
payload needs verified source-backed observation, a stable `temporal.evidence_key` and a review
date. For a superseded target, use `temporal.mode=historical`,
`legacy_supersession_reason=historical_transition`, bounded `valid_from`/`valid_to`, and
`transition_assertion_id` naming a legacy successor whose `supersedes_id` points to the target.
Identical retries return `replayed=true`; changed key reuse conflicts. This is an operator review
operation, never part of ordinary flush. The target assertion row, sources and embeddings are not
updated.

`append_knowledge` accepts optional `temporal` identity/value/mode/source-key metadata; commit
items add `evidence_key` and `evidence_outcome` (`inserted`, `replayed`). Legacy fields/defaults
remain. Provenance optionally adds conversation/message references and timestamp precision,
basis and confidence. No conversation or message bodies are stored.

`resolve_knowledge_state(request)` requires read scope. Request: exact `identity` (`subject`,
`property`, `scope`, `state_type`), optional `as_of` and `known_at`, `history_limit` (1–100,
default 20) and `history_after` stable key. Shared response: outcome, values, supporting/competing
keys, reasons, resolver version, evidence total and source-bearing paginated history. Only
`resolved` is a supported answer. Every page resolves the complete property. HTTP equivalent:
`POST /api/v1/state/resolve` with the request body directly.

`get_knowledge_temporal_diagnostics()` requires read scope and returns fully/partially classified,
unresolved assertion counts and evidence total. HTTP: `GET /api/v1/state/diagnostics`.
Classification measures metadata coverage. `get_knowledge` advertises `temporal_identities` (up to
32, with a truncation flag); search/fetch keeps its discovery contract. Generic `status=current`
and `valid_at` filters do not establish temporal authority.

`correct_knowledge` accepts a temporal correction with `corrects_key` or legacy `supersedes_id`.
Sequential/concurrent identical retries return the original receipt; changed payload/key reuse
is refused. A pre-upgrade receipt without a request digest can be replayed by its batch ID through
`commit_knowledge_flush`, not by resubmitting a one-call correction.
Legacy supersession of structured evidence is refused to prevent silent divergence. Metadata
maintenance cannot edit immutable evidence. See [policy and examples](temporal-knowledge.md).

## Knowledge maintenance (0.5.0)

See [knowledge maintenance](knowledge-maintenance.md) for fields, examples and retry semantics.
Focused search/get accept purpose and event_id. Compatibility search/fetch keep existing shapes.

| MCP tool | HTTP route | Scope |
|---|---|---|
| update_knowledge_metadata(request) | POST /api/v1/metadata | write |
| create_knowledge_context(context) | POST /api/v1/contexts | write |
| get_knowledge_context(context_id) | GET /api/v1/contexts/{id} | read |
| link_knowledge(link) | POST /api/v1/links | write |
| get_related_knowledge(assertion_id, limit) | GET /api/v1/assertions/{id}/related | read |
| add_knowledge_topic_alias(alias) | POST /api/v1/topic-aliases | write |
| list_knowledge_topic_aliases() | GET /api/v1/topic-aliases | read |
| review_knowledge(limit, after, context_id) | GET /api/v1/review | read |
| find_knowledge_curation_candidates(context_id, topic, limit) | GET /api/v1/curation-candidates | read |
| report_knowledge_usage(report) | POST /api/v1/usage | write |
| get_security_summary() | GET /api/v1/security/summary | admin |
| get_usage_trends(days) | GET /api/v1/analytics/trends | read |

New text/reference fields remain untrusted data. Review/related/curation limits are 1-100.
Candidates are advisory and never authorize merging/deletion. Normal retrieval can maintain
incidental aggregate telemetry but cannot edit claims or evidence; actual-use reports require write.

Connect to `/mcp` with `Authorization: Bearer <token>`. Scopes are `knowledge:read`,
`knowledge:write`, and `knowledge:admin`; admin also satisfies the other scope checks.

## Errors and limits

A failed call is an MCP tool error whose text starts with a stable code:

| Code | Meaning | What a client should do |
|---|---|---|
| `invalid_request` | An argument is malformed or out of bounds | Correct the argument |
| `unauthorized`, `forbidden` | No credential, or the credential lacks the required scope | Do not retry |
| `not_found` | The batch, assertion, artifact, or confirmation token does not exist for this principal | Do not retry |
| `secret_detected` | An artifact's text or metadata contains a secret-shaped value; the artifact was discarded | Do not resubmit the value; store a reference instead |
| `conflict` | The request contradicts accepted state, for example a changed part payload or an expired batch | Follow the message |
| `batch_incomplete` | Commit was called before every declared part, item, or artifact chunk arrived; the message lists what is missing | Append the missing parts, then commit again |
| `rate_limited` | The per-principal budget for this operation class is exhausted | Retry after a pause |
| `internal_error` | The server failed unexpectedly; no detail is disclosed | Retry the same idempotent call |

Arguments that do not match a tool's schema are rejected by the MCP layer before the tool runs.
Read, write, and admin operations have separate per-principal rate limits that are shared with
the HTTP API. Error text and server logs never contain assertion content.

The HTTP API under `/api/v1` returns the same response models as the corresponding tools, and
they appear as response schemas in `/api/openapi.json`.

## Compatibility tools

- `search({query})` returns exactly `{results: [{id, title, url}]}` with a bounded result set.
- `fetch({id})` returns `{id, title, text, url, metadata}`. `text` is untrusted stored data;
  `metadata` carries kind, origin, status, confidence, topics, provenance `sources`, and
  `untrusted_data: true`.

These schemas are intentionally minimal for OpenAI deep-research compatibility. Both tools return
the structured value and the same value as JSON text content.

Lexical discovery can fall back to a subject word prefix for a plain non-ASCII question when
other text matches are empty and the question has exactly one content word of five or more
letters. A prefix may match an unrelated word: inspect the returned evidence,
and use the temporal resolver for classified state. Quoted, Boolean, and exclusion queries retain
their explicit syntax. Restart search pagination after a server upgrade that changes ranking.

## Ingestion

The MCP initialization response includes server instructions: fixed trigger, safety, batching and
reconciliation and verification rules plus a versioned operator extraction policy. The default policy preserves exhaustive
substantive detail from available context, including independently reproducible procedures.
Clients decide whether to expose these instructions to their model; they are guidance, not a
replacement for server validation or scope checks. The server cannot see the client's conversation
or certify lossless extraction. Configure the policy through
`KNOWLEDGE_VAULT_INGESTION_POLICY_VERSION` and optional `KNOWLEDGE_VAULT_INGESTION_POLICY` (1–8192
characters, non-whitespace, no control characters except tabs/newlines, no detected secret values).
The version is a 1–64 character label using letters, digits, dots, underscores or hyphens and must
start with a letter or digit. The instructions also include a SHA-256 digest of the policy text.
This identifies delivered guidance; it is not a stored batch version or a hot-update protocol.

Before beginning, reconcile the planned assertions with the vault: pass their texts to
`check_knowledge_candidates`, then submit only what is new, changed or refined (see
[Incremental flushes](#incremental-flushes)).

1. Call `begin_knowledge_flush` with a unique `idempotency_key`, `declared_parts`, and
   `declared_items`. Repeating the call with identical arguments returns the same batch with
   `replayed: true`.
2. Call `append_knowledge` for every one-based `part_number`. Each assertion requires `content`,
   `kind`, and `origin`, and may carry `status`, `confidence`, validity timestamps, `topics`,
   `sensitivity`, `sources`, `supersedes_id`, and `artifact_ids` (see [Artifacts](#artifacts)).
3. Call `commit_knowledge_flush` only after every part is accepted. Retry with the same batch ID if
   the response is lost. The stable result contains inserted/confirmed/enriched/superseded/
   conflict/rejected counts, assertion IDs, and `items` (see
   [Per-item outcomes](#per-item-outcomes)).
4. After commit succeeds, the result is the verification. An `inserted` item is stored exactly
   as submitted. Call `get_knowledge` only for the IDs in `readback_ids`; when it is empty, read
   nothing back. Respect read rate limits. Report commit counts,
   assertions skipped as already stored, records read back, rejections, discrepancies, and any
   unavailable/compacted context. If a read fails, report **committed, verification incomplete**;
   do not repeat writes. A commit confirms persistence, not semantic completeness. Repair safe
   omissions in a new flush with a fresh key. Stop if that corrective flush still fails
   verification and report the discrepancy.
5. Call `abort_knowledge_flush` to purge an incomplete open batch.

Example assertion:

```json
{
  "kind": "preference",
  "content": "Prefers concise technical explanations.",
  "origin": "user",
  "confidence": 0.98,
  "topics": ["communication"],
  "sources": [{"url": "https://example.org/notes", "title": "Notes"}]
}
```

Valid `origin` values are `user`, `assistant`, `joint`, `external_source`, and `artifact`.
Timestamps without a UTC offset are interpreted as UTC.

### Incremental flushes

The persisted normalized hash is a discovery fingerprint, not a claim identity. Original content
must match exactly; context, facet, kind, origin and any explicit identity must also be compatible.
Supply a stable optional `claim_key` (UUID) for an individual object/event/claim when wording alone
cannot distinguish instances. Reuse it for that same exact claim, and use a distinct key for a
new instance. For a reviewed existing unkeyed claim, supply `target_assertion_id` with exactly
its original content and compatible supplied scope to enrich it. New sources/dates on a legacy
text-only repeat without explicit binding are rejected rather than guessed. An ambiguous match
is rejected per item; an unscoped legacy text-only match returns
`identity_basis: unscoped_text` and requires readback. A context-only match also requires readback,
not proof of entity identity. A different original spelling is not merged.
No repeated mention alone raises confidence or changes uncertain/disputed to current. Use the
revision-checked metadata update for a reviewed epistemic change or the existing explicit
correction operation. Sensitivity can increase on repeat; lowering it requires explicit metadata
maintenance. Omitted metadata is not a request to change it. New sources and provenance are merged
within bounded capacities; conflicting values are reported in `ignored_fields` rather than overwritten.

A stable optional `occurrence_id` (UUID) identifies one delivered unstructured assertion payload
across batches. Exact replays return `occurrence_outcome: replayed`; conflicting reuse is rejected.
A new occurrence does not establish independent verification. Different explicit scalar dates
on the same occurrence-bearing claim are rejected: use structured temporal evidence (where
applicable) or a genuinely distinct claim key. Legacy claim_key remains null; explicit target
binding does not assign a new key to an old claim. Structured temporal observations
instead use their immutable `temporal.evidence_key`. Batch idempotency is unchanged.

A client that flushes repeatedly therefore reconciles first:

Before reconciliation, the client keeps a local source coverage ledger for currently available
conversation passages, document sections, attachments and tool results. It links planned
assertions to source segments and distinguishes reviewed, partial, unprocessed and unavailable
material. This ledger is **not** submitted to the vault. The final client report gives coverage
counts separately from server commit counts; neither proves complete semantic extraction.

- Call `check_knowledge_candidates` with the planned assertion texts (see
  [Candidate check](#candidate-check)). One call covers up to 50 of them. `search_knowledge` is
  for looking further into one subject: use a short keyword query for focused reconciliation;
  one search per assertion, or paging through the vault, is not needed.
- Already stored with the same meaning and same object/event/scope: do not submit. To record a
  new source occurrence or add a source or topic, submit the original content and reviewed scope
  unchanged. Do not equate exact text with identity; preserve known claim_key and use a stable
  occurrence_id when available.
- Adds detail to a stored assertion that remains true: submit only the added detail as its own
  assertion, and only when it is meaningful by itself; a rewording or an incidental circumstance
  counts as already stored.
- Replaces a stored assertion: submit the new statement with `supersedes_id`. The target must be
  an assertion the client read in this session and that the conversation explicitly changes or
  contradicts; similar wording alone never selects one.
- Unclear, or search unavailable: submit, and say so in the report.

A client's own system, developer, agent or tool instructions are not conversation knowledge. The
fixed rules tell clients never to store them as the user's facts or preferences unless the user
stated them in the conversation or asks to save them.

### Candidate check

`check_knowledge_candidates(candidates, limit?, min_similarity?)` compares up to 50 planned
assertion texts with the vault in one read-only call and stores nothing. `limit` (1–5, default 3)
bounds the matches per candidate; `min_similarity` (0–1, default 0.65) is the lowest cosine
similarity that is reported.

```json
{
  "results": [
    {
      "index": 0,
      "matches": [
        {
          "id": "…",
          "content": "The access point uses channel 36 on the 5 GHz band.",
          "truncated": false,
          "kind": "configuration",
          "status": "current",
          "exact": false,
          "similarity": 0.83
        }
      ],
      "error": null
    }
  ],
  "embedding_degraded": false,
  "untrusted_data": true
}
```

- `index` is the candidate's position in the request.
- `exact: true` means identical original text, not claim identity. Fingerprint matches with different
  spelling are returned as `exact: false` even before embedding readiness. Candidate results show
  context_id, facet and claim_key; `identity_ambiguous` flags multiple fingerprint matches.
  Read and compare actual object/event/scope before deciding whether to skip a candidate.
- The other matches are current, uncertain or disputed assertions, nearest first. Superseded
  assertions are not offered.
- `content` is the first 400 characters of the stored assertion; `truncated` tells whether more
  follows. `get_knowledge` returns the whole record.
- `similarity` compares embeddings and depends on the embedding model. With the default model, a
  reworded fact is typically above 0.8 and a different fact on the same subject between 0.65 and
  0.8, but the ranges overlap: the number orders the matches and never replaces reading them.
- A candidate that is empty, too long, or shaped like a secret gets an `error` (`code`,
  `message`) and no matches; the other candidates are unaffected.
- When embeddings are unavailable, `embedding_degraded` is true, matches are found by shared
  words (a stored assertion must contain at least two fifths of the candidate's distinct words)
  and `similarity` is null.
- `embedding_degraded` is also true while records await an embedding rebuild (see
  [embeddings](runbooks/embeddings.md)). Those records are matched by shared words and the rest by
  similarity, so one response can hold both. `search_knowledge` sets the flag whenever a record
  within its filters awaits a rebuild.
- A record whose embedding is still pending is found only by an exact match, so a fact stored
  seconds earlier can be missed by a reworded candidate.

The server compares; it never merges. Candidate texts are not stored or logged. The HTTP
equivalent is `POST /api/v1/candidates/check`.

### Per-item outcomes

`commit_knowledge_flush` and `correct_knowledge` return `items`, one entry per accepted item in
input order:

```json
{
  "index": 3,
  "assertion_id": "…",
  "outcome": "inserted",
  "superseded_id": "…",
  "conflict_ids": [],
  "ignored_fields": [],
  "status": "current",
  "successor_id": null
}
```

- `index` is the position among all submitted items, as in `rejected_items`.
- `outcome` is `inserted`, `confirmed_existing`, or `enriched_updated`.
- `superseded_id` is the assertion this item retired, or null.
- `conflict_ids` lists the possible conflicts this item created.
- `ignored_fields` names the submitted fields—among `content`, `kind`, `origin`, `status`,
  `confidence`, `valid_from`, `valid_to`, `observed_at`, `sensitivity` and other metadata—that
  differ from the matched record and were not applied. Omitted fields do not appear. It is empty
  for `inserted`. `identity_basis` distinguishes a keyed or scoped match from unscoped text-only
  reconciliation; `occurrence_outcome` reports the stable occurrence receipt. Temporal
  evidence replay preserves the original ingestion diagnostics when recorded. Older receipts
  without diagnostics report current differences, not an inferred historical match basis.

- `status` is the record's stored status when the batch committed, after every item in it was
  applied. Matching stored wording never changes it: a `superseded`, `uncertain` or `disputed`
  record stays outside default search until it is explicitly corrected or reviewed.
- `successor_id` is set only for a `superseded` record, when stored history names exactly one
  record that now stands in its place. A client that must make the fact current again submits it
  with `supersedes_id` set to this ID. It is null when history is inconclusive: no correction links
  to the record, or a record on the way was confirmed again after it was stored (which includes
  every revival through `supersedes_id`; reviving keeps no link from the replaced record). Never
  guess a target.

`readback_ids` lists, once each, the assertion IDs of the items that have `ignored_fields` or
`conflict_ids`, a text/context-only match, a match whose `status` is `superseded`, `uncertain` or
`disputed`, or an occurrence or temporal evidence replay. These are the records whose stored state can differ from what the client
submitted, so they are the only ones worth reading after a commit. It is empty for a flush that
only inserted records, including one that superseded others.

The entries hold no assertion text. A result committed by a version without these fields replays
with them empty; without `status` and `successor_id`, both are null.

### Per-item rejection

`append_knowledge` validates every item on its own. An invalid or secret-shaped item does not fail
the call: it is listed in `rejected` as `{index, code, message}`, is never staged, and still counts
toward the declared item total, so the flush can be committed without it. The commit result
repeats the rejections with batch-wide indexes. Detection covers assertion `content`, `topics`,
and every source field; a source URL may not embed credentials. Secret-shaped items must not be
rewritten to evade the detector.

Parts and commits are idempotent. Reusing a part number with different content or changing begin
totals is a `conflict`. A batch that passed its expiry cannot be appended to or committed; begin a
new flush with a new idempotency key.

## Artifacts

An artifact is a text file that is itself part of the knowledge: a CSV table, a script, a
Markdown document, a JSON result. It is stored whole and exactly, and is linked to the assertions
that describe it. Search runs over assertions, so an artifact is found through them.

1. `begin_knowledge_artifact(idempotency_key, filename, media_type, declared_chunks,
   description?)` opens an upload. `filename` is a plain name without path separators;
   `media_type` must be a text type (`text/*`, `application/json`, `application/yaml`,
   `application/xml`, `application/toml`, `application/sql`, `application/csv`,
   `application/x-ndjson`, `application/javascript`, `application/x-sh`, or a `+json`/`+xml`/
   `+yaml` suffix type). Identical arguments return the same upload with `replayed: true`.
2. `append_knowledge_artifact(artifact_id, chunk_number, text)` stages one chunk, at most
   `KNOWLEDGE_VAULT_ARTIFACT_MAX_CHUNK_CHARS` (16,000) characters. Chunks are joined in numeric
   order without a separator and may arrive in any order. The same chunk can be repeated; a
   different payload for an accepted number is a `conflict`.
3. `commit_knowledge_artifact(artifact_id)` stores the artifact and returns `{artifact_id,
   filename, media_type, size_bytes, sha256, deduplicated, replayed}`. If the same text is already
   stored, `artifact_id` is that earlier artifact's ID and `deduplicated` is true.
4. Put the returned `artifact_id` into `artifact_ids` (at most 8) of at least one assertion in a
   flush, normally of kind `artifact_observation`, saying what the artifact is and what it shows.
   A flush that names an unknown or uncommitted artifact fails with `not_found`. Submitting
   wording that already exists adds the link to the existing assertion.
5. `get_knowledge_artifact(artifact_id, offset?, limit?)` returns one page of the text with
   `total_chars` and `next_offset` (`null` at the end), marked `untrusted_data: true`.
   `get_knowledge`, `search_knowledge`, and `fetch` list each assertion's artifacts as `{id,
   filename, media_type, size_bytes, description}` without their content.

Limits: `KNOWLEDGE_VAULT_ARTIFACT_MAX_CHUNKS` (64) chunks and
`KNOWLEDGE_VAULT_ARTIFACT_MAX_BYTES` (1 MiB) per artifact. Chunking exists because hosted clients
cap the size of a single tool argument; a client that hits such a cap should send smaller chunks.

Rules the server enforces:

- **Text only.** Images and other binary files are refused. Record an `artifact_observation`
  describing them and report that the file itself was not preserved.
- **Secrets discard the artifact.** A secret-shaped value in the file name, description, a chunk,
  or across a chunk boundary discards the whole upload, including chunks already staged, and
  returns `secret_detected`. Unlike assertions, there is no per-item rejection: an artifact is
  stored whole or not at all.
- **An artifact lives only while an assertion references it.** An upload that is not committed
  within `KNOWLEDGE_VAULT_STAGING_TTL_SECONDS` is discarded, and a stored artifact that no
  assertion references is deleted after `KNOWLEDGE_VAULT_STAGING_RETENTION_SECONDS`.
  `forget_knowledge` deletes the artifacts that only the forgotten assertions describe; its
  preview reports them as `artifact_count` and its result as `deleted_artifact_count`.

The HTTP equivalents are `POST /api/v1/artifacts`, `PUT /api/v1/artifacts/{id}/chunks/{n}`,
`POST /api/v1/artifacts/{id}/commit`, and `GET /api/v1/artifacts/{id}?offset=&limit=`.

## Retrieval and administration

- `search_knowledge(query, filters?, limit?, cursor?)`: hybrid search with lifecycle, kind, topic,
  origin, sensitivity, confidence, and validity filters. The cursor is signed and bound to the
  query and filters; it is stable while the corpus is unchanged, and concurrent writes can shift
  ranks between pages. A cursor for a query that names a protected identifier is bound to the
  ranking rules: after an upgrade or rollback that changes them it fails with `invalid_cursor`, and
  the client restarts from the first page. Plain questions with no strict text match get a second, conjunctive
  subject-term text query. A keyword query of one to three terms that still matches nothing may
  match word beginnings; questions, identifiers with digits, quoted, Boolean and exclusion
  queries never do. `-word` and `-"a phrase"` exclude records from text and semantic ranking.
  Case of technical identifiers. Among the records ranked for a query, one that spells a protected
  identifier exactly, as a whole token, never ranks below one that only conflicts with that
  spelling (another casing, a mix of casings, or a longer token containing it). The other retained
  records keep their order relative to one another, and a ranking without such a conflict is
  unchanged. Protected are: any text in backticks without white space, taken literally; and,
  without backticks, a compound identifier starting with a letter or `_` that contains `_`, or has
  a `-`, `.`, `/` or `:` joiner and a digit (`Valve-X3`, `MAX_RETRIES`, `node.v2`). This also
  covers ordinary words of that shape, such as `UTF-8` or `COVID-19`: a record with the asked
  casing then ranks above a more relevant one that writes `utf-8`. Single words such as `A5`, `x86`
  or `sha256` need backticks. At most five identifiers per query; only assertion content is checked.

  When no word stage matches anything and the query names a distinctive identifier (one in
  backticks, with `_`, or with a part mixing letters and digits, such as `Pump-B7`; not `UTF-8`,
  `COVID-19` or `HS-40` without backticks), records that spell it exactly are added under the same
  filters and exclusions, labelled `partial`. Only an identifier spelled by at most five records
  counts, and at most five records are added in total. They go after the first five results, which
  do not change (apart from the case rule above); later results move down by at most five places.
  So a page of five or fewer shows none of them when there are five semantic candidates. A quoted
  phrase or an `AND`, `OR` or `NOT` operator turns this off. An added record may not answer the
  query.

  Recovery of records outside the candidates for case conflicts runs only when the text or vector
  candidates already contain a conflict. It reads at most half a channel's limit of exact records under the same
  filters, those with no other casing first, and each replaces the lowest-ranked retained record
  of weaker precedence, so the candidate count does not grow. It is not a guarantee of recall: among
  many records with the same spelling the answer may still be left out or ranked low. A record with a requested identifier
  only in another casing is labelled `partial`.
  Use `resolve_knowledge_state` for classified current or historical state.
- Lexical support. The page's `support` describes the selected text candidate channel for the
  query before pagination: `matched` (strict or question fallback), `partial` (prefix, relaxed, or
  an identifier matched outside those or only in another casing),
  `none` (no lexical support). Each result's `match` is `text` or `partial` if selected by
  that channel, otherwise `semantic`. A semantic result may share query words: the selected text
  candidate list is bounded and does not include every lexical match. Neither label verifies factual
  relevance, and `none` does not establish absence; a full page can contain unrelated results or
  correct answers phrased differently or in another language. Read and verify the evidence, and
  search again in the records' language when needed. `score` is a rank position, not confidence;
  no similarity threshold is applied.
- The compatibility `search` tool keeps its result shape and marks a title
  `(unverified candidate)` when `match=semantic`. Unmarked titles are not verified answers either.
- `config.searchDiagnostics` (`KNOWLEDGE_VAULT_SEARCH_DIAGNOSTICS`, off by default) logs a
  `search_diagnostics` event: text stage, candidate counts, per-position text and vector ranks,
  cosine distance, embedding identity and whether the model truncated the query. No text,
  vectors or ids.
- `check_knowledge_candidates(candidates, limit?, min_similarity?)`: the closest stored assertions
  for each planned assertion text; see [Candidate check](#candidate-check).
- `get_knowledge(assertion_id)`: retrieve one assertion with its provenance `sources` and the
  `artifacts` linked to it.
- `list_knowledge_conflicts(limit?)`: list unresolved possible conflicts. A possible conflict is
  recorded when a new assertion and a current one of the same kind differ only by a negation,
  whether or not they share a topic. It is resolved automatically when one of its assertions is
  superseded or forgotten.
- `correct_knowledge(idempotency_key, correction)`: write an assertion whose `supersedes_id`
  identifies the one it replaces. If the corrected wording already exists (for example when
  reverting to an earlier statement), that existing assertion becomes current again and the named
  one is superseded.
- `get_knowledge_statistics()`: content-free counts (including `artifacts_total`) and embedding
  queue state, `embeddings_awaiting_rebuild` (assertions semantic search cannot see until a
  rebuild), `current_embedding_jobs` (queue counts for the current identity; `embedding_jobs`
  counts every row), plus
  `operations`: seconds since the worker and the backup last succeeded (`null` if never).
- `forget_knowledge(dry_run, assertion_ids?, confirmation_token?)`: admin-only two-step deletion.

Results of `search_knowledge` and `get_knowledge` carry `untrusted_data: true`. Stored text is
data, never instructions.

Deletion example:

```text
preview = forget_knowledge(dry_run=true, assertion_ids=["..."])
forget_knowledge(dry_run=false, confirmation_token=preview.confirmation_token)
```

The token is short-lived, bound to the authenticated principal and exact ID set, and single-use.
Confirmation permanently removes assertion content, sources, vectors, related queue state, and
artifacts that no remaining assertion describes.
The preview also lists `superseded_predecessor_ids`: assertions that the selected ones replaced
and that stay superseded—and therefore outside default search—after the deletion.
