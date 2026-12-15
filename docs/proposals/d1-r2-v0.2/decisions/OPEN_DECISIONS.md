# Decision Register — Open Decisions

This register intentionally does not invent the 10 owner decisions referenced by Backend Contract v1.1 Section 15. The full v1.1 file must be inspected to reproduce all 10 accurately.

| Decision | Current evidence | Status |
|---|---|---|
| Evidence precedence when multiple proof types exist | Backend review reports this is open | OPEN — define priority and conflict resolution |
| Ambiguous publications that cannot be proven | Backend review reports this is open | OPEN — quarantine, exclude or manual review; never auto-publish |
| Exact 10 owner decisions | Only count and examples were provided in the report | BLOCKED — inspect complete Section 15 |
| GB versus GiB for 10 GB cache | Unit convention not explicit | OPEN — v0.2 uses decimal bytes and is configurable |
| Remote server-side full-text search | Windows has local dual FTS5; remote search is not frozen | OPEN — default is local FTS, D1 B-tree indexes |
| Snapshot shard format/compression | Full Windows transfer DTO was not supplied | OPEN — confirm shard format and compression |

Other decisions must be copied from the full Contract v1.1 Section 15 rather than reconstructed from memory or guessed.
