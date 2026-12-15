import { describe, expect, it } from "vitest";
import { AwsClient } from "aws4fetch";
import { createBlobPresignedUrl, type R2SigningEnv } from "../src/storage/r2";
import { blobObjectKey } from "../src/storage/object-key";

const accountId = process.env.OUMIJIA_M3_R2_NONPROD_ACCOUNT_ID ?? "";
const bucketName = process.env.OUMIJIA_M3_R2_NONPROD_BUCKET_NAME ?? "";
const accessKeyId = process.env.OUMIJIA_M3_R2_NONPROD_ACCESS_KEY_ID ?? "";
const secretAccessKey = process.env.OUMIJIA_M3_R2_NONPROD_SECRET_ACCESS_KEY ?? "";
const configured = Boolean(accountId && bucketName && accessKeyId && secretAccessKey);

const r2Env: R2SigningEnv = {
  R2_ACCOUNT_ID: accountId,
  R2_BUCKET_NAME: bucketName,
  R2_ACCESS_KEY_ID: accessKeyId,
  R2_SECRET_ACCESS_KEY: secretAccessKey,
};
const encoder = new TextEncoder();

async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return [...digest].map((value) => value.toString(16).padStart(2, "0")).join("");
}

async function deleteObject(key: string): Promise<void> {
  const encodedPath = key.split("/").map(encodeURIComponent).join("/");
  const url = `https://${accountId}.r2.cloudflarestorage.com/${encodeURIComponent(bucketName)}/${encodedPath}`;
  const signer = new AwsClient({
    accessKeyId,
    secretAccessKey,
    service: "s3",
    region: "auto",
    retries: 0,
  });
  const signed = await signer.sign(new Request(url, { method: "DELETE" }));
  const response = await fetch(signed, { redirect: "error", signal: AbortSignal.timeout(15000) });
  if (response.status !== 204 && response.status !== 200 && response.status !== 404) {
    throw new Error("R2 non-production cleanup failed with HTTP " + response.status);
  }
}

/**
 * Manual non-production test only.
 *
 * Normal CI skips this suite because credentials are not present. The manual
 * workflow additionally requires an explicit dispatch confirmation and a
 * dedicated bucket whose name begins with "oumijia-m3-nonprod-".
 */
describe.skipIf(!configured)("Cloudflare R2 non-production object E2E", () => {
  it("PUTs, GETs, resumes with Range, verifies SHA-256, and deletes a synthetic object", async () => {
    expect(accountId).toMatch(/^[0-9a-f]{32}$/);
    expect(bucketName).toMatch(/^oumijia-m3-nonprod-[a-z0-9-]{1,48}$/);
    expect(accessKeyId.length).toBeGreaterThan(0);
    expect(secretAccessKey.length).toBeGreaterThan(0);

    const payload = encoder.encode(
      "OUMIJIA M3 R2 NON-PRODUCTION E2E — synthetic file — " + crypto.randomUUID(),
    );
    const sha256 = await sha256Hex(payload);
    const objectKey = blobObjectKey(sha256);
    let cleanupRequired = false;

    try {
      const put = await createBlobPresignedUrl(r2Env, sha256, "PUT", 300);
      expect(put.method).toBe("PUT");
      expect(put.expires_at).toBeTruthy();
      cleanupRequired = true;

      const uploaded = await fetch(put.url, {
        method: "PUT",
        headers: put.required_headers,
        body: payload,
        redirect: "error",
        signal: AbortSignal.timeout(20000),
      });
      expect(uploaded.status).toBe(200);

      const get = await createBlobPresignedUrl(r2Env, sha256, "GET", 300);
      expect(get.method).toBe("GET");
      const fullResponse = await fetch(get.url, {
        method: "GET",
        redirect: "error",
        signal: AbortSignal.timeout(20000),
      });
      expect(fullResponse.status).toBe(200);
      const fullBytes = new Uint8Array(await fullResponse.arrayBuffer());
      expect(fullBytes).toEqual(payload);
      expect(await sha256Hex(fullBytes)).toBe(sha256);

      const firstEnd = Math.min(7, payload.length - 1);
      const firstRange = await fetch(get.url, {
        headers: { Range: `bytes=0-${firstEnd}` },
        redirect: "error",
        signal: AbortSignal.timeout(20000),
      });
      expect(firstRange.status).toBe(206);
      const firstBytes = new Uint8Array(await firstRange.arrayBuffer());
      expect(firstBytes).toEqual(payload.slice(0, firstEnd + 1));

      const secondStart = firstEnd + 1;
      const secondRange = await fetch(get.url, {
        headers: { Range: `bytes=${secondStart}-${payload.length - 1}` },
        redirect: "error",
        signal: AbortSignal.timeout(20000),
      });
      expect(secondRange.status).toBe(206);
      const secondBytes = new Uint8Array(await secondRange.arrayBuffer());
      const resumed = new Uint8Array(firstBytes.length + secondBytes.length);
      resumed.set(firstBytes, 0);
      resumed.set(secondBytes, firstBytes.length);
      expect(resumed).toEqual(payload);
      expect(await sha256Hex(resumed)).toBe(sha256);
    } finally {
      if (cleanupRequired) await deleteObject(objectKey);
    }
  });
});
