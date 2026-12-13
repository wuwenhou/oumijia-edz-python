# M3 Integration Alignment

Status: PROPOSED / NOT FROZEN.

This document tracks the local/mock integration gate across the three M3 branches. It does not approve API DTOs, commercial policy, deployment, paid resources or production actions.

## Current remote baselines

- Cloudflare: `agent/m3-cloudflare-d1-workers-r2` @ `9c05fdcf91e1b85cc1da60133ee027891b635c0c`
- Backend: `agent/m3-license-server-telegram-sync` @ `252fc593eb959f8b5408737e50a609bff8f68de4`
- Windows: `agent/m3-windows-catalog-client` @ `16ba267a437301e8306969c450e21be9b81f3235`

## Confirmed implementation-level compatibility candidates

1. The Python session issuer signs the ASCII bytes `oumj1.` plus the Base64URL-encoded payload segment (not decoded JSON). The Cloudflare verifier uses the same input. A shared synthetic vector and cross-language test are still required.
2. Python `BaseHTTPRequestHandler.self.path` includes query text; Cloudflare signs `URL.pathname + URL.search`. The proposed canonical target is exact raw path plus query, with no query sorting or percent-decoding/re-encoding. A shared vector and negative tests are still required.
3. Windows M3 reports `deflate` verified and `zstd` not verified. ZIP/deflate remains a first-integration candidate only; the exact SQLite export schema, manifest canonical bytes, deterministic sort key and container details are not frozen.

## Blocking alignment items

| ID | Topic | Required decision or evidence |
|---|---|---|
| IA-01 | License Key refresh | Windows says key is transient; Backend protocol says re-activate using stored key. Do not persist silently. Owner must choose explicit re-entry or approve OS-vault persistence. |
| IA-02 | Session revocation | Worker token verifier validates signature/claims only. Define which operations call License Server, cache TTL, outage behavior and offline grace. |
| IA-03 | Quota | Example `3 / 86400` is not approved policy. Mark illustrative or omit until owner decides. |
| IA-04 | Device ID | Define installation-ID vs hardware-derived ID, reinstall/restore behavior and owner-controlled rebind. |
| IA-05 | Reservation | Specify terminal-state replay, ambiguous commit retry and signed-URL expiry relative to reservation expiry. |
| IA-06 | Event identity | Current Python event ID hashes delimiter-joined identity and payload JSON; operation is omitted. Define canonical JSON bytes, operation inclusion, tuple-conflict response, payload byte limit and batch limit. |
| IA-07 | Cache fill | Do not return raw R2 `object_key` to Sync Agent. Use opaque job/authorization handles and one-object scoped upload authorization. |
| IA-08 | Snapshot barrier | On 503 `SNAPSHOT_BUILD_IN_PROGRESS`, leave events pending, do not advance contiguous SENT checkpoint, honor `Retry-After`, and retry the same event IDs and payload. Lease loss must abort publication. |
| IA-09 | Snapshot DTO | AGENT-01 must specify customer SQLite tables/columns/indexes, stable sort key, manifest canonicalization/hash and ZIP/deflate container details. Do not export operational M1 schema. |
| IA-10 | filename_key_v1 | Resolve whether `@edz-file:` is Windows-local or cross-system canonical. Supply Unicode/Vietnamese/path/punctuation/prefix-boundary vectors. Do not rewrite M1 data silently. |
| IA-11 | Download | Freeze URL type, host allow-list, required headers and TTL only after R2 request shape is agreed. Never issue URL before eligibility, availability and successful reserve. |
| IA-12 | Version gate | Client version remains UNASSIGNED and supported-client list remains DRAFT/default-deny/empty until owner approval. |

## Cross-workstream acceptance gate

- Python and TypeScript pass the same session-token and internal-HMAC test vectors byte-for-byte.
- C# consumes the session as an opaque credential and demonstrates redaction; activation/download DTO tests run after the interface is agreed.
- Outbox 503 test proves PENDING state and checkpoint remain unchanged; replay uses identical event IDs and payload bytes.
- Snapshot lock tests prove writes are blocked while the lease is live, a stale fence cannot publish READY, and all shard SHA/size/integrity checks pass before publication.
- Windows tests cover interrupted staging, previous-catalog preservation, Add-in lifecycle, EPLAN restart and MSI upgrade/rollback before runtime integration.

## Open owner decisions

Quota tier/window, device re-binding, License Key storage/recovery UX, minimum client version and any offline grace remain owner decisions. This document does not infer answers.

## Safety boundary

Documentation, synthetic fixtures, local SQLite, mock Worker and local tests only. No remote D1, R2 bucket, Worker deployment, route/domain/secret mutation, paid feature, live Telegram, production License Server, real License Key or main merge.
