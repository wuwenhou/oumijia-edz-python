import { describe, expect, it } from "vitest";
import vectors from "../../../contracts/m3/m3_cross_language_vectors.v1.json";
import { verifySessionToken } from "../src/auth/session";
import {
  canonicalInternalHmacInput,
  signInternalRequest,
} from "../src/auth/internal-hmac";

describe("M3 shared cross-language vectors", () => {
  it("verifies the exact synthetic oumj1 session token vector", async () => {
    const vector = vectors.session_token;
    const claims = await verifySessionToken(vector.token, {
      resolveKey: (kid) => kid === "vector-kid-01" ? vector.test_key_utf8 : null,
      nowSeconds: 1_800_000_100,
    });

    expect(claims.sub).toBe("lic_vector_0001");
    expect(claims.dev).toBe("device-hash-vector-01");
    expect(claims.aud).toBe("edz-catalog");
    expect(claims.kid).toBe("vector-kid-01");
  });

  it("reproduces the exact synthetic Worker-to-License-Server HMAC vector", async () => {
    const vector = vectors.internal_request_hmac;
    const canonical = canonicalInternalHmacInput(
      vector.method,
      vector.raw_path_and_query,
      vector.timestamp_ascii,
      vector.nonce_ascii,
      vector.body_sha256_hex,
    );
    expect(new TextDecoder().decode(canonical)).toBe(vector.canonical_input_utf8);

    const headers = await signInternalRequest({
      method: vector.method,
      pathAndQuery: vector.raw_path_and_query,
      body: vector.body_utf8,
      secret: vector.test_key_utf8,
      nowSeconds: Number(vector.timestamp_ascii),
      nonce: vector.nonce_ascii,
    });
    expect(headers.get("X-OUMIJIA-Signature")).toBe(vector.signature_hex);
  });

  it("treats raw query order and percent-escape spelling as signature input", async () => {
    const vector = vectors.internal_request_hmac;
    const sign = (pathAndQuery: string) => signInternalRequest({
      method: vector.method,
      pathAndQuery,
      body: vector.body_utf8,
      secret: vector.test_key_utf8,
      nowSeconds: Number(vector.timestamp_ascii),
      nonce: vector.nonce_ascii,
    });

    const original = await sign(vector.raw_path_and_query);
    const reordered = await sign("/internal/v1/catalog/events?cursor=a%2Fb&batch=1");
    const lowercaseEscape = await sign("/internal/v1/catalog/events?batch=1&cursor=a%2fb");

    expect(reordered.get("X-OUMIJIA-Signature")).not.toBe(original.get("X-OUMIJIA-Signature"));
    expect(lowercaseEscape.get("X-OUMIJIA-Signature")).not.toBe(original.get("X-OUMIJIA-Signature"));
  });
});
