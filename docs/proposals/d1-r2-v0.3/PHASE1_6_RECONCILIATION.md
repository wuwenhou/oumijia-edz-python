# OUMIJIA EDZ Library v2 — PHASE 1.6 Reconciliation

**Status:** Coordinator review complete; proposal only. No Owner decision is approved. No SQL, source code, Cloudflare resource, or production system was changed.

## Verified inputs

- Contract v1.1: `main` @ `82ccbdeb184108004eedc7b99ec9b45ddca92e55`.
- Owner Decisions Review: `agent/phase1-5-backend-decisions-review` @ `fa59d893845ef582ad7a228f9579ea4be2a07045`.
- D1 schema audit: same branch @ `367204dae4ac7ba008b00bb67001ff541319d5f9`.
- D1/R2 v0.2: `coord/phase-1-5-d1-r2-v0.2` @ `36ddc980794fb837998c4c0378d3b713294e77d5`.
- Windows review: `agent/phase1-5-windows-compat-review` @ `1d78e549a35fc4ffeea6041cc0f3c69fbdb7db8e`.
- Backend source review target: rc27 `1b15b116f604977885cbec968de84f1f20be7899`; this is not proven to match reported runtime image `3d3c630`.

Agent 01's commit was verified as exactly one new report file. Agent 02's decision review and schema audit are now remotely available; ACK/RESULT/COMMIT/DONE comments are present on Issue #3.

## Phase 1.5 outcome

- AGENT 01: **2 PASS / 9 GAP / 1 BLOCKED**. Review accepted as a completed read-only deliverable.
- AGENT 02: all **10 Owner decisions remain OWNER DECISION REQUIRED**; none are approved.
- Audit arithmetic discrepancy: report Summary says **17 PASS / 24 GAP / 6 BLOCKED**, but individual audit rows A1–I4 and J1–J6 count **17 PASS / 25 GAP / 6 BLOCKED** (48 rows). Correct the summary or identify the row to exclude.

## Cross-agent decisions for v0.3

1. **Exact product key:** add a canonical exact `part_key`/EPLAN part-key column. Do not substitute normalized manufacturer part number.
2. **Content vs catalogue identity:** SHA-256 is content/blob identity and can be unique in `blob_objects`/local file cache. It must not be the catalogue-row key.
3. **Publication identity:** Contract §4.1 defines `catalog_artifact_id` from `(destination_id, destination_message_id, part_key)`. Keep this immutable tuple. Do not naïvely create local IDs by concatenating values unless escaping is specified; use a composite key or server-issued opaque ID.
4. **Multi-product relation:** preserve `relation_type`; distinguish PRIMARY exact-part mapping from RELATED mappings. Materialized Windows rows should preserve the relation identity.
5. **Current/latest selection:** a unique current version per publication-derived artifact does not select one latest output across all publications for a `part_key`. Model current selection at product/part-key level after the D-04 policy is approved.
6. **Publication evidence:** only fully validated `LEGACY_UPLOAD_PROOF` or `ACK_V24` branches qualify. `SOURCE_INVENTORY` alone never qualifies. If both proof types refer to the same message, all identity/hash/size/file fields must agree; conflicts or incomplete proof go to quarantine.
7. **Validation:** keep publication provenance separate from validation. Validation attempts are append-only and bound to exact SHA. `UNKNOWN` means no accepted validation evidence in a derived projection; it is not a stored evidence row.
8. **Metadata:** preserve SQL NULL plus `metadata_state`; never invent metadata from filenames.
9. **Search vs download:** separate search visibility, download policy eligibility and byte availability. An R2 cache miss must not make a valid catalogue item disappear from search. Model `PENDING_CACHE` separately from `UNAVAILABLE`.
10. **Lifecycle:** explicit `WITHDRAW` tombstones, `event_id` idempotency, monotonic `entity_revision`, and retained history; never infer deletion from absence.
11. **Snapshot:** bind opaque delta cursor to the exact immutable snapshot data cut. Add previous snapshot, minimum client version, shard encoding/compression/hash/size/row count. Do not expose internal D1 sequence as the API cursor.
12. **Download:** request by `version_id`; resolve R2 object key server-side; presigned URL is a short-lived bearer secret, memory-only and redacted from logs/history.
13. **Windows release gates:** actual .NET provider FTS5/tokenizers, trigger integrity, WAL checkpoint, no-open-handle swap and crash recovery remain unproven.

## Important identity/cardinality ambiguity

Contract §4.1 defines `catalog_artifact_id` per destination-message/part-key publication. Contract §8 also requires multiple confirmed outputs for one exact `part_key` and a deterministic current/default choice. D1 v0.2's `catalog_artifacts → artifact_versions → catalog_publications` structure plus a unique-current-per-artifact index does not by itself solve selection across all publications for one part key.

**Coordinator direction:** preserve every publication immutably; implement current/default selection across a product's publication set, not merely within one publication artifact. Do not freeze the physical schema until these entities and cardinalities are explicit.

## Recommended Owner defaults — all unapproved

| Decision | Recommended default |
|---|---|
| D-01 SOURCE_ORIGINAL visibility | Searchable after all identity/publication gates; label “Original source file — EPLAN import not independently verified.” |
| D-02 STRUCTURAL_ONLY visibility | Hidden until persisted SHA-bound structural PASS exists and label is approved; then “Package structure checked — EPLAN import not confirmed.” |
| D-03 EPLAN version | Supported-version matrix; store exact version/build/environment per evidence. |
| D-04 latest/default | Trusted confirmed publication time; tie-break destination ID then message ID; if time is not trustworthy, do not auto-select. Preserve older records. |
| D-05 filename conflict | Preserve separate candidates but quarantine/hide same normalized filename with different SHA until review; never overwrite. |
| D-06 distribution | Architect for snapshot + deltas; first customer release may start with full snapshot and enable deltas after benchmark/replay/rollback tests. |
| D-07 quota charge | Reserve idempotently before URL; commit when client reports matching SHA and size; expire/release failures. Treat confirmation as client assertion. |
| D-08 LEGACY vs ACK | Either complete branch can qualify; if both exist for the same publication require agreement; incomplete/conflicting evidence is quarantined. |
| D-09 ambiguous retirement | Operator-only `UNPROVEN_ARCHIVED`; preserve history/files, never label sent, exclude from capacity only after explicit Owner command. |
| D-10 validation writers | Append-only structural PASS/FAIL writer for trusted runtime; EPLAN evidence writer restricted to authorized operator/controlled runner. |

These are recommendations, not policy. The Owner must explicitly approve or amend D-01…D-10.

## Required v0.3 schema corrections

Carry forward audit gaps: explicit part_key; documented publication tuple; hash lowercase-hex checks; positive EDZ size; VERIFIED evidence requires matching SHA and positive size; evidence/publication cross-table eligibility; structural evidence constraints; validation type/current-result semantics; conflict flags fail closed; metadata AVAILABLE provenance and EAN checks; stable quarantine reason codes; withdrawal reason/history; updated timestamps; unique entity revisions; previous snapshot/min client/delta manifest/watermark; explicit eligibility view; typed source evidence refs; bounded JSON payloads; validate D1 AUTOINCREMENT behaviour. Define the License Server quota ledger owner to avoid duplicate authorities.

The audit's six J blockers are tied to D-01/02/03/05, D-08, D-09, D-03, D-06 and D-07. D-10 additionally affects validation writers, evidence rules and caller permissions.

## Gates before SQL freeze or implementation

- Owner approval/deferment of D-01…D-10.
- Resolve publication/artifact/version/product cardinality and product-level current selection.
- Verify image provenance `3d3c630` vs rc27 source `1b15b11`.
- Freeze API DTOs, error envelope, cursor lifetime/reset, snapshot hash scope/format/compression and signed URL policy.
- Validate on disposable D1 and benchmark 3M rows; test consistent snapshot watermark.
- Test R2 multipart/resume, checksum, duplicate-fill race, eviction leases and URL expiry.
- Test Windows provider, FTS tokenizers, WAL, atomic swap and crash recovery.
- Run synthetic integration tests for both evidence branches, conflicts, relations, replay/tombstones, cache fill, authorization, SHA mismatch and idempotent quota.

**Conclusion:** D1/R2 v0.2 remains a proposal-only design skeleton, not an acceptable migration baseline. This Phase 1.6 report grants no merge, production change, Cloudflare resource creation, Worker deployment, service restart or MSI build.
