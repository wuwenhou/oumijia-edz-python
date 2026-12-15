# M3 Backend → Worker device-key event inbox (local candidate)

Status: implemented on the Cloudflare branch for local Miniflare/D1 only. The endpoint is not deployed to Cloudflare production and the key ring uses synthetic test material in tests.

## Wire contract

- Method/path: `POST /internal/v1/device-keys/events`.
- Required service headers: `X-OUMIJIA-Kid`, `X-OUMIJIA-Timestamp` (decimal Unix seconds), `X-OUMIJIA-Nonce`, `X-OUMIJIA-Signature` (lowercase 64-character HMAC-SHA256 hex), and `Content-Type: application/json`.
- HMAC input is UTF-8 with LF separators and no trailing LF:
  `UPPERCASE_METHOD\n<raw path+query>\n<decimal timestamp>\n<nonce>\n<lowercase hex SHA-256(raw body bytes)>`.
- Timestamp window: ±300 seconds. Nonce is inserted atomically into D1 and retained for 600 seconds. The exact bytes hashed are the exact bytes parsed/sent.
- Worker resolves `X-OUMIJIA-Kid` only through `INTERNAL_HMAC_KEYS_JSON` (JSON map of key ID to UTF-8 shared secret). Unknown KID is denied. This is independent from Lease and revocation Ed25519 keys.

## Request

```json
{
  "schema_version": 1,
  "events": [{
    "event_id": "dk_<32 lowercase hex>",
    "license_id": "<trusted Backend license identifier>",
    "device_hash": "<identifier bound by Backend online enrolment>",
    "action": "ENROLL",
    "public_key_hex": "<64 lowercase hex Ed25519 public key>",
    "revision": 1
  }]
}
```

An ENROLL or REVOKE event must include `license_id`, copied from Backend's authenticated online-session binding `(license_id, device_hash) → public_key`; Worker never accepts the mapping from customer routes. REVOKE has `public_key_hex: null`. Batch size is 1–50.

The Worker recomputes the deterministic ID:
`dk_ + first 32 lowercase hex of SHA-256(canonical UTF-8 JSON({license_id, device_hash, action, public_key_hex, revision}))`.
The object is canonical-sorted JSON (Python `json.dumps(sort_keys=True, separators=(",", ":"))` semantics, UTF-8). `license_id` is part of event identity so IDs are scoped to the authenticated license/device binding; this matches Backend `DeviceKeyEvent` on commit `b5e13883505b5a3dd1fe6c129658f0f67480ce0d`.

## Response

The public API envelope is retained; per-event ACKs are under `data.acks`:
```json
{
  "api_version": 1,
  "request_id": "<opaque>",
  "data": {"acks": [{"ack_event_id": "dk_...", "status": "APPLIED|DUPLICATE|CONFLICT", "worker_key_id": "wk_..."}]},
  "error": null
}
```

Only exact event replay returns DUPLICATE. A different event for the same `(license_id, device_hash, revision)`, a non-monotonic revision, or an event ID mismatch returns CONFLICT. ENROLL replaces a key only with a higher revision. REVOKE marks the device key revoked and changes matching ACTIVE offline grants to REVOKED. Both actions are idempotent; D1 event identity is durable.

## Gating

- This endpoint is internal-only and is not a customer route. `src/index.ts` registers only this internal endpoint; existing catalogue/session routes remain fail-closed.
- AGENT-02 Backend commit `b5e13883505b5a3dd1fe6c129658f0f67480ce0d` now includes trusted `license_id`, unwraps `data.acks`, sends `X-OUMIJIA-Kid`, uses `public_key_hex: null` for REVOKE, and carries the refreshed HMAC body vector. Worker validation and tests must use the same `event_id` identity formula including `license_id`; this exact point is covered by the cross-agent identity regression test. Backend's 13/13 tests are mock-Worker tests, not a live request to Cloudflare.
- This event inbox handles device-key ENROLL/REVOKE. It does not enable the separate signed revocation-event v2 stream. Revocation `kid` v2 remains gated on owner + Backend + Windows ACK of one versioned golden vector.
- HMAC secrets, real customer keys and production D1/R2 are not configured. No deploy or customer route activation.
