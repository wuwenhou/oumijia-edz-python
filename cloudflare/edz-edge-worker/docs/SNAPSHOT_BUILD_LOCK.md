# M3 D1 snapshot consistency lock

This is an additive application migration after the accepted M2 D1-safe base migration.

It adds a single snapshot build lease and a monotonically increasing fencing counter.
While a lease is live, BEFORE triggers reject INSERT/UPDATE/DELETE on every table
that can change customer-visible catalogue rows, evidence, validation, availability,
or the sync watermark. D1.batch rolls back a multi-statement writer request if one
of its writes is rejected.

Snapshot flow:
1. acquireSnapshotBuildLock() atomically captures high_watermark_seq and a new
   fence token while closing the write gate;
2. an external snapshot builder reads bounded D1 pages at that fixed cut and writes
   SQLite shard files; renew the lease throughout export/upload;
3. upload each shard to private R2 and verify provider SHA-256 and size;
4. register the manifest/shards as BUILDING, then transition READY only while the
   same build ID, owner and fence token are valid;
5. release the lock after READY. The durable Sync Agent outbox retries queued
   catalogue changes after the gate is released.

Lease expiry reopens the gate. The old builder is fenced out and must abandon its
unpublished snapshot; it cannot READY or release a successor's lock. The builder
must stop if lease renewal fails.

The Worker does not attempt to create the SQLite file in one request. Snapshot
export/build remains an external bounded process coordinated through the lock.
No remote Cloudflare resource or deployment is created by this migration.
