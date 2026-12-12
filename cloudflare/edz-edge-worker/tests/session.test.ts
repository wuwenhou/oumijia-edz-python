import { describe, expect, it } from "vitest";
import { verifySessionToken, type SessionClaims } from "../src/auth/session";

const secret = "test-session-signing-key-at-least-32-bytes-long";
const claims: SessionClaims = {
  sub: "lic_opaque_12345678",
  dev: "device-hash-12345678",
  aud: "edz-catalog",
  iat: 1_800_000_000,
  exp: 1_800_003_600,
  jti: "session-12345678",
  plan: "basic",
  kid: "test-kid-01",
};

function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}

async function signToken(value: SessionClaims): Promise<string> {
  const payload = base64Url(new TextEncoder().encode(JSON.stringify(value)));
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signature = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode("oumj1." + payload));
  return "oumj1." + payload + "." + base64Url(new Uint8Array(signature));
}

describe("License-Key session token verifier", () => {
  it("verifies a signed token and returns only validated claims", async () => {
    const token = await signToken(claims);
    const verified = await verifySessionToken(token, {
      resolveKey: (kid) => kid === "test-kid-01" ? secret : null,
      nowSeconds: 1_800_000_100,
    });
    expect(verified.sub).toBe(claims.sub);
    expect(verified.dev).toBe(claims.dev);
  });

  it("supports key rotation by resolving the token kid", async () => {
    const previousKeyToken = await signToken(claims);
    const verified = await verifySessionToken(previousKeyToken, {
      resolveKey: (kid) => kid === "test-kid-01" ? secret : null,
      nowSeconds: 1_800_000_100,
    });
    expect(verified.kid).toBe("test-kid-01");
  });

  it("rejects a stale or modified signature", async () => {
    const token = await signToken(claims);
    const parts = token.split(".");
    const signature = parts[2];
    const tampered = "oumj1." + parts[1] + "." +
      (signature[0] === "A" ? "B" : "A") + signature.slice(1);
    await expect(verifySessionToken(tampered, {
      resolveKey: () => secret,
      nowSeconds: 1_800_000_100,
    })).rejects.toThrow(/signature/);
  });

  it("rejects expired, wrong-audience and overlong-lived tokens", async () => {
    const expired = await signToken({ ...claims, iat: 1_799_996_400, exp: 1_800_000_000 });
    await expect(verifySessionToken(expired, {
      resolveKey: () => secret,
      nowSeconds: 1_800_000_001,
    })).rejects.toThrow(/expired/);

    const wrongAudience = await signToken({ ...claims, aud: "other-service" });
    await expect(verifySessionToken(wrongAudience, {
      resolveKey: () => secret,
      nowSeconds: 1_800_000_100,
    })).rejects.toThrow(/service/);

    const tooLong = await signToken({ ...claims, exp: claims.iat + 3601 });
    await expect(verifySessionToken(tooLong, {
      resolveKey: () => secret,
      nowSeconds: 1_800_000_100,
    })).rejects.toThrow(/lifetime/);
  });

  it("rejects an unknown signing key", async () => {
    const token = await signToken(claims);
    await expect(verifySessionToken(token, {
      resolveKey: () => null,
      nowSeconds: 1_800_000_100,
    })).rejects.toThrow(/key is unknown/);
  });
});
