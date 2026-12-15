# M3 Local Read-Only Catalogue Session Authenticator Candidate

**Status: CODED + MOCK-TESTED / NO PRODUCTION KEY / NOT REGISTERED IN WORKER ROUTES.**

## Implementation

- `src/auth/catalog-session-authenticator.ts` exposes `createLocalCatalogSessionAuthenticator()`.
- `src/snapshot/authenticated-route-candidate.ts` composes that authenticator with the isolated v1 snapshot HTTP route candidate.
- The trusted signing key is resolved only through an injected `SessionKeyResolver(kid)`. No fallback key, embedded secret, Worker secret binding or production key value is added.
- Client version is parsed as canonical `MAJOR.MINOR.PATCH.BUILD` before key lookup.
- It delegates token integrity/claim checks to `verifySessionToken()` in `src/auth/session.ts`: `oumj1.<payload>.<signature>`, HMAC-SHA-256 over `oumj1.<payload>`, canonical base64url, key selected by signed `kid`, required `sub/dev/aud/iat/exp/jti/plan/kid`, audience exactly `edz-catalog`, future-iat skew at most 300 seconds, and TTL no more than 3600 seconds.
- It maps malformed/expired/audience-invalid tokens to 401 and a key resolver/crypto infrastructure failure to retryable 503. It never logs or returns the token/claims.

## Revocation semantics and boundary

This is the Backend protocol's **read-only catalogue** path. The Backend protocol permits local signature verification for read-only catalogue access until the signed token expires (maximum one hour). The License Server's `sessions` row remains authoritative for revocation at the next server-authoritative operation. Activation, reserve, commit and release must continue to call the License Server and must never authorize from this local verifier alone.

The authenticator therefore does **not** query current License Key status or the session-revocation table on every catalogue read. It does not provide offline grace beyond the existing unexpired-token policy. A request requiring a server-authoritative state change must fail closed when the License Server is unavailable.

## Test evidence

`tests/snapshot-authenticated-route-candidate.test.ts` signs synthetic `oumj1` tokens with a test-only HMAC key and exercises the complete bearer → local token verification → v1 envelope → manifest SHA / shard resolver flow. It checks valid manifest access and shard URL resolution; tampered signature; wrong audience; expired token; unknown `kid`; malformed client version before key lookup; unavailable key store; and no token/object-key leakage.

Cloudflare Actions run [49303954040](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49303954040) passed **22/22 Vitest files, 186/186 tests**, TypeScript typecheck, local Miniflare migrations, the M1 schema absence probe (`generation`/`payload_ref`), and snapshot write-barrier/internal nonce conformance. The current suite also covers the complete signed `oumj1` → bounded fake-D1 → manifest/HMAC → `pr1_` resolver → signer E2E.

## Not implemented / no authority implied

- No production session-signing secret or `kid` key ring has been configured.
- No actual License Server session lookup/revocation API has been connected. The local-read semantics above are based on the Backend protocol draft.
- No D1 snapshot registry reader, `generation` or persisted `payload_ref` migration, R2 signer or real signed URL has been wired.
- The composition factory is not imported by `src/index.ts`. Production `/api/v1/catalog/snapshot/*` remains 503 `SESSION_AUTH_NOT_CONFIGURED`.
- No route deployment, remote D1/R2 operation, customer session, real License Key, or production request has been performed.
