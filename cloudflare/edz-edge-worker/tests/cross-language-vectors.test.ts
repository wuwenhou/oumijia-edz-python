import { describe, expect, it } from "vitest";
import vectors from "../../../contracts/m3/m3_cross_language_vectors.v1.json";
import { verifySessionToken } from "../src/auth/session";
import {
  canonicalInternalHmacInput,
  signInternalRequest,
  verifyInternalHmacRequest,
  type InternalAuthDatabase,
  type InternalAuthStatement,
} from "../src/auth/internal-hmac";
import type { D1Result } from "../src/catalog/repository";

class VectorStatement implements InternalAuthStatement {
  private values: Array<string | number | null> = [];

  constructor(
    private readonly sql: string,
    private readonly usedNonces: Set<string>,
  ) {}

  bind(...values: Array<string | number | null>): InternalAuthStatement {
    this.values = values;
    return this;
  }

  async all<T>(): Promise<D1Result<T>> {
    if (this.sql.startsWith("SELECT nonce FROM internal_request_nonces")) {
      const nonce = String(this.values[0]);
      return {
        success: true,
        results: (this.usedNonces.has(nonce) ? [{ nonce } as T] : []),
      };
    }
    if (this.sql.startsWith("INSERT INTO internal_request_nonces")) {
      const nonce = String(this.values[0]);
      if (this.usedNonces.has(nonce)) throw new Error("UNIQUE constraint failed");
      this.usedNonces.add(nonce);
      return { success: true, results: [{ nonce } as T] };
    }
    return { success: true, results: [] };
  }
}

class VectorNonceDb implements InternalAuthDatabase {
  private readonly usedNonces = new Set<string>();

  prepare(sql: string): InternalAuthStatement {
    return new VectorStatement(sql, this.usedNonces);
  }

  async batch<T = unknown>(statements: InternalAuthStatement[]): Promise<Array<D1Result<T>>> {
    return Promise.all(statements.map((statement) => statement.all<T>()));
  }
}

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

  it("reproduces and verifies the exact synthetic Worker-to-License-Server HMAC vector", async () => {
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

    const request = new Request(`https://edge.test${vector.raw_path_and_query}`, {
      method: vector.method,
      headers,
      body: vector.body_utf8,
    });
    const verified = await verifyInternalHmacRequest(request, {
      DB: new VectorNonceDb(),
      INTERNAL_HMAC_SECRET: vector.test_key_utf8,
    }, { nowSeconds: Number(vector.timestamp_ascii) });
    expect(new TextDecoder().decode(verified.body)).toBe(vector.body_utf8);
    expect(verified.nonce).toBe(vector.nonce_ascii);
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
