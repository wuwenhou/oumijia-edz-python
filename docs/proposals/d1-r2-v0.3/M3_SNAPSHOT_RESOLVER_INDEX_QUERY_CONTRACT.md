# M3 Snapshot Resolver — Bounded D1 Read Contract

**Status: query contract candidate only; no D1 migration or query adapter is implemented.**

## Goal

The customer shard resolver must not load the entire catalog_snapshot_shards table into Worker memory. The previous in-memory loadShardResolverIndex() interface was unsuitable for a multi-million-row catalogue. The route candidate now calls loadShardResolverContext(payloadRef) and supplies a bounded SnapshotShardResolverReadContext to the pure resolver.

## Required read plan

1. **Global opaque-reference lookup** — exact match across every snapshot state, not only READY rows:

```sql
SELECT snapshot_id, shard_number, payload_ref, object_key,
       sha256, size_bytes, row_count
FROM catalog_snapshot_shards
WHERE payload_ref = ?
LIMIT 2;
```

The application must return at most two rows. Zero rows is not found; one row is the unique match; two rows is a fail-closed uniqueness violation. A future approved migration should add a global UNIQUE index on payload_ref; the bounded two-row read remains a defensive check for legacy/corrupt data. The lookup must not filter only READY snapshots, since duplicate references in retired or failed snapshots must also be detected.

2. **Single parent snapshot** — use the snapshot_id from the unique global match to load exactly one catalog_snapshots row. A missing parent is not found; the snapshot must be READY. The projection must provide the wire adapter's immutable fields, including positive generation, public w1_ token, minimum client version and the approved ZIP-only compression value.

3. **Complete parent shard set** — query only the matched parent:

```sql
SELECT snapshot_id, shard_number, payload_ref, object_key,
       sha256, size_bytes, row_count
FROM catalog_snapshot_shards
WHERE snapshot_id = ?
ORDER BY shard_number
LIMIT 2049;
```

The wire contract currently caps a manifest at 2,048 shards. Fetching 2,049 rows gives the resolver a bounded sentinel: more than 2,048 is rejected before manifest serialization or URL signing. The parent set is checked for contiguous shard numbering, matching parent IDs, unique pr1_ references, SHA/size/row-count totals and ZIP-Deflate mapping.

## Application-side consistency checks

The pure resolver enforces all of the following before calling the injected object signer:

- Global lookup result contains at most two rows and every returned row has exactly the requested payload_ref.
- There is exactly one global match.
- The parent snapshot ID agrees with that matched row and its state is READY.
- The parent shard set contains exactly one row with the target reference.
- The target parent-shard descriptor must match the global lookup row on snapshot ID, shard number, payload_ref, object key, SHA-256, size and row count.
- The complete parent shard set must successfully build a valid schema-v3 wire manifest.
- The object signer receives only the private object_key and requested TTL. It never receives the API bearer/session token.

The route returns only the short-lived HTTPS URL, its expiry, SHA-256, size and validated required headers. It never serializes object_key, D1 sequence numbers, session bearer, or signing credentials.

## Existing-schema blocker

The current M1 migration migrations/0001_catalog_m1.sql has neither catalog_snapshots.generation nor catalog_snapshot_shards.payload_ref. It also does not persist a compression column in catalog_snapshots; the current internal publish manifest knows compression, but a customer read projection must not guess it from object keys. Therefore this query contract cannot yet run against the existing D1 schema.

A separately reviewed migration must define generation semantics, immutable globally unique payload_ref values and an explicit ZIP-only compression proof/field. It must add the corresponding indexes before any route wiring. Existing rows remain unservable until rebuilt with the approved v3 fields. No migration, D1 write, route registration, R2 operation, Worker secret or deployment is performed by this proposal.

## Test evidence

- Unit tests cover duplicate global matches, mismatched parent/global descriptors and unbounded index results.
- Route tests verify loadShardResolverContext(payloadRef) receives the exact opaque reference and malformed path segments are rejected before any registry query.
- The authenticated route candidate verifies the oumj1 session before registry access and proves that the object signer is called with exactly two parameters: private object key and TTL.
- These are synthetic row/mocked signer tests, not D1 query or R2 end-to-end evidence.
