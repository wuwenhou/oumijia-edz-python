import { describe, expect, it } from "vitest";
import {
  canonicalInternalHmacInput,
  signInternalRequest,
  verifyInternalHmacRequest,
  type InternalAuthDatabase,
  type InternalAuthStatement,
} from "../src/auth/internal-hmac";
import type { D1Result } from "../src/catalog/repository";

class FakeStatement implements InternalAuthStatement {
  private values: Array<string | number | null> = [];
  constructor(
    private readonly sql: string,
    private readonly execute: (sql: string, values: Array<string | number | null>) => unknown[],
  ) {}
  bind(...values: Array<string | number | null>): InternalAuthStatement {
    this.values = values;
    return this;
  }
  async all<T>(): Promise<D1Result<T>> {
    return { success: true, results: this.execute(this.sql, this.values) as T[] };
  }
}

class FakeNonceDb implements InternalAuthDatabase {
  used = new Set<string>();
  prepare(sql: string): InternalAuthStatement {
    return new FakeStatement(sql, (query, values) => {
      if (query.startsWith("SELECT nonce FROM internal_request_nonces")) {
        return this.used.has(String(values[0])) ? [{ nonce: values[0] }] : [];
      }
      if (query.startsWith("INSERT INTO internal_request_nonces")) {
        const nonce = String(values[0]);
        if (this.used.has(nonce)) throw new Error("UNIQUE constraint failed");
        this.used.add(nonce);
        return [{ nonce }];
      }
      return [];
    });
  }
  async batch<T = unknown>(statements: InternalAuthStatement[]): Promise<Array<D1Result<T>>> {
    return Promise.all(statements.map((statement) => statement.all<T>()));
  }
}

const secret = "internal-hmac-test-secret-with-at-least-32-bytes";
const oldSecret = "previous-internal-hmac-test-secret-at-least-32-bytes";
const nowSeconds = 1_800_000_000;

describe("internal service HMAC", () => {
  it("signs and verifies the exact method + path/query + body canonical input", async () => {
    const body = JSON.stringify({ events: [{ event_id: "ev-1" }] });
    const headers = await signInternalRequest({
      method: "POST",
      pathAndQuery: "/internal/v1/catalog/events?batch=1",
      body,
      secret,
      nowSeconds,
      nonce: "nonce-12345678",
    });
    const request = new Request("https://edge.test/internal/v1/catalog/events?batch=1", {
      method: "POST",
      headers,
      body,
    });
    const result = await verifyInternalHmacRequest(request, {
      DB: new FakeNonceDb(),
      INTERNAL_HMAC_SECRET: secret,
    }, { nowSeconds });
    expect(result.nonce).toBe("nonce-12345678");
    expect(new TextDecoder().decode(result.body)).toBe(body);
  });

  it("rejects body tampering and path/query tampering", async () => {
    const body = JSON.stringify({ ok: true });
    const headers = await signInternalRequest({
      method: "POST",
      pathAndQuery: "/internal/v1/catalog/events?batch=1",
      body,
      secret,
      nowSeconds,
      nonce: "nonce-body-12345",
    });
    const tamperedBody = new Request("https://edge.test/internal/v1/catalog/events?batch=1", {
      method: "POST",
      headers,
      body: JSON.stringify({ ok: false }),
    });
    await expect(verifyInternalHmacRequest(tamperedBody, {
      DB: new FakeNonceDb(),
      INTERNAL_HMAC_SECRET: secret,
    }, { nowSeconds })).rejects.toThrow(/authentication failed/);

    const tamperedPath = new Request("https://edge.test/internal/v1/catalog/events?batch=2", {
      method: "POST",
      headers,
      body,
    });
    await expect(verifyInternalHmacRequest(tamperedPath, {
      DB: new FakeNonceDb(),
      INTERNAL_HMAC_SECRET: secret,
    }, { nowSeconds })).rejects.toThrow(/authentication failed/);
  });

  it("rejects a leading-zero timestamp even when its HMAC is otherwise valid", async () => {
    const body = "{}";
    const pathAndQuery = "/internal/v1/catalog/events";
    const timestamp = "01800000000";
    const nonce = "nonce-leading-0001";
    const bodyHash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(body)))]
      .map((byte) => byte.toString(16).padStart(2, "0")).join("");
    const canonical = canonicalInternalHmacInput("POST", pathAndQuery, timestamp, nonce, bodyHash);
    const key = await crypto.subtle.importKey(
      "raw",
      new TextEncoder().encode(secret),
      { name: "HMAC", hash: "SHA-256" },
      false,
      ["sign"],
    );
    const signature = [...new Uint8Array(await crypto.subtle.sign("HMAC", key, canonical))]
      .map((byte) => byte.toString(16).padStart(2, "0")).join("");
    const request = new Request("https://edge.test" + pathAndQuery, {
      method: "POST",
      headers: {
        "X-OUMIJIA-Timestamp": timestamp,
        "X-OUMIJIA-Nonce": nonce,
        "X-OUMIJIA-Signature": signature,
      },
      body,
    });

    await expect(verifyInternalHmacRequest(request, {
      DB: new FakeNonceDb(),
      INTERNAL_HMAC_SECRET: secret,
    }, { nowSeconds })).rejects.toMatchObject({ code: "UNAUTHORIZED" });
  });

  it("accepts the previous secret only during an overlap configuration", async () => {
    const body = "{}";
    const headers = await signInternalRequest({
      method: "POST",
      pathAndQuery: "/internal/v1/catalog/events",
      body,
      secret: oldSecret,
      nowSeconds,
      nonce: "nonce-rotate-1234",
    });
    const request = new Request("https://edge.test/internal/v1/catalog/events", {
      method: "POST", headers, body,
    });
    const result = await verifyInternalHmacRequest(request, {
      DB: new FakeNonceDb(),
      INTERNAL_HMAC_SECRET: secret,
      INTERNAL_HMAC_PREVIOUS_SECRET: oldSecret,
    }, { nowSeconds });
    expect(result.nonce).toBe("nonce-rotate-1234");
  });

  it("rejects stale timestamps and nonce replay", async () => {
    const body = "{}";
    const headers = await signInternalRequest({
      method: "POST",
      pathAndQuery: "/internal/v1/catalog/events",
      body,
      secret,
      nowSeconds,
      nonce: "nonce-replay-1234",
    });
    const db = new FakeNonceDb();
    const first = new Request("https://edge.test/internal/v1/catalog/events", {
      method: "POST", headers, body,
    });
    await verifyInternalHmacRequest(first, {
      DB: db, INTERNAL_HMAC_SECRET: secret,
    }, { nowSeconds });

    const second = new Request("https://edge.test/internal/v1/catalog/events", {
      method: "POST", headers, body,
    });
    await expect(verifyInternalHmacRequest(second, {
      DB: db, INTERNAL_HMAC_SECRET: secret,
    }, { nowSeconds })).rejects.toThrow(/already been used/);

    const staleHeaders = await signInternalRequest({
      method: "POST",
      pathAndQuery: "/internal/v1/catalog/events",
      body,
      secret,
      nowSeconds: nowSeconds - 301,
      nonce: "nonce-stale-12345",
    });
    const stale = new Request("https://edge.test/internal/v1/catalog/events", {
      method: "POST", headers: staleHeaders, body,
    });
    await expect(verifyInternalHmacRequest(stale, {
      DB: new FakeNonceDb(), INTERNAL_HMAC_SECRET: secret,
    }, { nowSeconds })).rejects.toThrow(/outside the allowed window/);
  });
});
