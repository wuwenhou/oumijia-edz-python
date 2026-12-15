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

The current M1 migration migrations/0001_catalog_m1.sql has neither catalog_snapshots.generation nor catalog_snapshot_shards.payload_ref. Therefore the resolver SQL cannot yet run against the existing D1 schema.

No separate compression column is required for this candidate: the repository derives compression only by comparing every private object_key byte-for-byte with snapshotShardObjectKey(snapshot_id, shard_number, 'zip'), 'zstd' or 'none'. The wire adapter accepts only the proven ZIP mapping and rejects the other two. A missing, mixed or non-canonical object-key pattern fails closed; the repository never guesses codec from a loose suffix match.

A separately reviewed migration must define generation semantics, immutable globally unique payload_ref values and the supporting indexes before any route wiring. Existing rows remain unservable until rebuilt with the approved v3 fields. No migration, D1 write, route registration, R2 operation, Worker secret or deployment is performed by this proposal.

## Test evidence

- Unit tests cover duplicate global matches, mismatched parent/global descriptors and unbounded index results.
- Route tests verify loadShardResolverContext(payloadRef) receives the exact opaque reference and malformed path segments are rejected before any registry query.
- The authenticated route candidate verifies the oumj1 session before registry access and proves that the object signer is called with exactly two parameters: private object key and TTL.
- The D1 adapter implementation is in `src/snapshot/d1-resolver-source-candidate.ts`; its 6 tests use fake D1 query results and verify `LIMIT 2`, parent-only `LIMIT 2049`, watermark derivation, duplicate detection, object-key proof and fail-closed behavior with the M1 schema.
- Cloudflare CI [49294019560](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49294019560) passed the 21/21 file, 184/184 test D1-repository baseline.
- The composed authenticated HTTP → bounded fake-D1 → HMAC manifest → `pr1_` shard resolver → signer mock E2E is covered by [49295904358](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49295904358), which passes **22/22 files, 185/185 tests**, plus TypeScript and local Miniflare write-barrier/nonce checks.
- These are synthetic row/fake-D1/mocked signer tests, not a real D1 query, R2 end-to-end request or Worker route.
- The composed HTTP E2E uses only fake D1 rows and a mock signer. It does not constitute a real D1 query, R2 request or deployed Worker route.
