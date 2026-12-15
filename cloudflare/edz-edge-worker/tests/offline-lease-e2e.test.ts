import { readFileSync } from "node:fs";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import worker from "../src/index";
import { signInternalRequest } from "../src/auth/internal-hmac";
import { canonicalJson, deviceProofMessage } from "../src/offline-lease/protocol";

const encoder = new TextEncoder();

async function applySqlStatements(db: { prepare(sql: string): { run(): Promise<unknown> } }, source: string): Promise<void> {
  const statements = source
    .split("\n")
    .filter((line) => !line.trimStart().startsWith("--"))
    .join("\n")
    .split(";")
    .map((statement) => statement.trim())
    .filter(Boolean);
  for (const statement of statements) {
    await db.prepare(statement).run();
  }
}
const secret = "local-e2e-only-internal-secret-32-bytes-minimum";
const versionId = "version_e2e_0001";
const licenseId = "license_e2e_0001";
const deviceHash = "device_e2e_0001";

function toBase64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replaceAll("=", "").replaceAll("+", "-").replaceAll("/", "_");
}
function toHex(bytes: Uint8Array): string {
  return [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}
function randomNonce(): string {
  return crypto.randomUUID().replace(/-/g, "");
}
async function makeKeyPair(): Promise<CryptoKeyPair> {
  return await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]) as CryptoKeyPair;
}
async function rawPublicHex(key: CryptoKey): Promise<string> {
  return toHex(new Uint8Array(await crypto.subtle.exportKey("raw", key)));
}
async function signLease(pair: CryptoKeyPair, now: number, sha: string, size: number) {
  const claims = {
    v: 2,
    typ: "offline-lease",
    iss: "oumijia-license-server",
    aud: "oumijia-catalog",
    kid: "local-e2e-kid",
    sub: licenseId,
    dev: deviceHash,
    plan: "FREE",
    period_start: now - 60,
    period_end: now + 30 * 86400,
    period_index: 0,
    grant_id: "grant_e2e_0001",
    lease_id: "lease_e2e_0001",
    credits_granted: 30,
    iat: now - 10,
    exp: now + 3600,
  };
  const payload = toBase64Url(encoder.encode(canonicalJson(claims)));
  const input = encoder.encode("oumj-lease1." + payload);
  const signature = toBase64Url(new Uint8Array(await crypto.subtle.sign(
    { name: "Ed25519" }, pair.privateKey, input,
  )));
  return {
    token: "oumj-lease1." + payload + "." + signature,
    publicKeyHex: await rawPublicHex(pair.publicKey),
  };
}
async function makeProof(pair: CryptoKeyPair, downloadId: string, now: number) {
  const nonce = randomNonce();
  const timestamp = String(now);
  const message = deviceProofMessage("grant_e2e_0001", downloadId, nonce, timestamp);
  const signature = toBase64Url(new Uint8Array(await crypto.subtle.sign(
    { name: "Ed25519" }, pair.privateKey, message,
  )));
  return { nonce, timestamp, signature };
}

describe("Offline Lease real local D1 + R2 route", () => {
  let mf: Miniflare;
  let db: Awaited<ReturnType<Miniflare["getD1Database"]>>;
  let bucket: Awaited<ReturnType<Miniflare["getR2Bucket"]>>;
  let env: Record<string, unknown>;
  let leaseToken = "";
  let devicePair: CryptoKeyPair;
  let bodyBytes: Uint8Array;
  let objectKey = "";
  let sha256 = "";
  let sizeBytes = 0;

  beforeAll(async () => {
    mf = new Miniflare(convertV4MiniflareOptions({
      script: 'export default { async fetch() { return new Response("miniflare-ready"); } };',
      modules: true,
      compatibilityDate: "2026-12-15",
      d1Databases: { DB: "oumijia-offline-lease-e2e" },
      r2Buckets: { EDZ_BUCKET: "oumijia-offline-lease-e2e" },
    }));
    db = await mf.getD1Database("DB");
    bucket = await mf.getR2Bucket("EDZ_BUCKET");

    const migration3 = readFileSync(new URL("../migrations/0003_internal_request_nonces.sql", import.meta.url), "utf8");
    const migration4 = readFileSync(new URL("../migrations/0004_offline_lease.sql", import.meta.url), "utf8");
    await applySqlStatements(db, migration3);
    await applySqlStatements(db, migration4);
    await applySqlStatements(db, [
      "CREATE TABLE catalog_artifacts(catalog_artifact_id TEXT PRIMARY KEY,lifecycle_state TEXT NOT NULL)",
      "CREATE TABLE catalog_publications(publication_id TEXT PRIMARY KEY,catalog_artifact_id TEXT NOT NULL,publication_state TEXT NOT NULL)",
      "CREATE TABLE blob_objects(blob_id TEXT PRIMARY KEY,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,object_key TEXT NOT NULL,object_state TEXT NOT NULL,verified_sha256 TEXT,verified_size_bytes INTEGER)",
      "CREATE TABLE artifact_versions(version_id TEXT PRIMARY KEY,catalog_artifact_id TEXT NOT NULL,blob_id TEXT NOT NULL,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,version_state TEXT NOT NULL)",
    ].join(";"));

    bodyBytes = encoder.encode("OUMIJIA M3 OFFLINE LEASE LOCAL E2E - private R2 payload - verified bytes.");
    sizeBytes = bodyBytes.byteLength;
    sha256 = toHex(new Uint8Array(await crypto.subtle.digest("SHA-256", bodyBytes)));
    objectKey = "edz/sha256/" + sha256.slice(0, 2) + "/" + sha256 + ".edz";
    const digest = await crypto.subtle.digest("SHA-256", bodyBytes);
    await bucket.put(objectKey, bodyBytes, { sha256: digest });

    await db.prepare("INSERT INTO catalog_artifacts VALUES(?,?)").bind("artifact_e2e_0001", "ACTIVE").run();
    await db.prepare("INSERT INTO catalog_publications VALUES(?,?,?)").bind("publication_e2e_01", "artifact_e2e_0001", "RECORDED").run();
    await db.prepare("INSERT INTO blob_objects VALUES(?,?,?,?,?,?,?)").bind(
      "blob_e2e_0001", sha256, sizeBytes, objectKey, "AVAILABLE", sha256, sizeBytes,
    ).run();
    await db.prepare("INSERT INTO artifact_versions VALUES(?,?,?,?,?,?)").bind(
      versionId, "artifact_e2e_0001", "blob_e2e_0001", sha256, sizeBytes, "ACTIVE",
    ).run();

    const now = Math.floor(Date.now() / 1000);
    const leasePair = await makeKeyPair();
    const signedLease = await signLease(leasePair, now, sha256, sizeBytes);
    leaseToken = signedLease.token;
    devicePair = await makeKeyPair();
    env = {
      APP_ENV: "local",
      OFFLINE_LEASE_LOCAL_ENABLED: "true",
      DB: db,
      EDZ_BUCKET: bucket,
      OFFLINE_LEASE_PUBLIC_KEYS_JSON: JSON.stringify({ "local-e2e-kid": signedLease.publicKeyHex }),
      INTERNAL_HMAC_SECRET: secret,
    };
  });

  afterAll(async () => {
    await mf?.dispose();
  });

  it("syncs a device key with HMAC, serves 30 committed downloads, and blocks a concurrent 31st credit", async () => {
    const publicKeyHex = await rawPublicHex(devicePair.publicKey);
    const syncPath = "/internal/v1/offline-lease/device-keys";
    const syncBody = JSON.stringify({
      license_id: licenseId,
      device_hash: deviceHash,
      public_key_hex: publicKeyHex,
    });
    const syncHeaders = await signInternalRequest({
      method: "POST",
      pathAndQuery: syncPath,
      body: syncBody,
      secret,
      nonce: "device-key-sync-e2e-0001",
    });
    const syncResponse = await worker.fetch(new Request("https://edge.test" + syncPath, {
      method: "POST", headers: syncHeaders, body: syncBody,
    }), env as never);
    expect(syncResponse.status).toBe(200);
    const syncEnvelope = await syncResponse.json() as {
      api_version: number; request_id: string; data: { accepted: boolean; status: string } | null;
      error: null | { code: string };
    };
    expect(syncEnvelope.api_version).toBe(1);
    expect(syncEnvelope.request_id).toBeTruthy();
    expect(syncEnvelope.data?.accepted).toBe(true);
    expect(syncEnvelope.data?.status).toBe("DEVICE_KEY_REGISTERED");
    expect(syncEnvelope.error).toBeNull();

    // Replaying the exact internal HMAC nonce must fail closed.
    const replayResponse = await worker.fetch(new Request("https://edge.test" + syncPath, {
      method: "POST", headers: syncHeaders, body: syncBody,
    }), env as never);
    expect(replayResponse.status).toBe(401);
    expect((await replayResponse.json() as { error: { code: string } }).error.code).toBe("UNAUTHORIZED_REPLAY");

    const download = async (downloadId: string) => {
      const proof = await makeProof(devicePair, downloadId, Math.floor(Date.now() / 1000));
      return worker.fetch(new Request("https://edge.test/api/v1/offline/download", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "X-OUMIJIA-Offline-Lease": leaseToken,
          "X-OUMIJIA-Device-Proof": proof.signature,
          "X-OUMIJIA-Device-Nonce": proof.nonce,
          "X-OUMIJIA-Device-Timestamp": proof.timestamp,
        },
        body: JSON.stringify({ version_id: versionId, download_id: downloadId }),
      }), env as never);
    };

    // A client must not be able to select a different R2 key.
    const forged = await worker.fetch(new Request("https://edge.test/api/v1/offline/download", {
      method: "POST",
      headers: { "content-type": "application/json", "X-OUMIJIA-Offline-Lease": leaseToken },
      body: JSON.stringify({ version_id: versionId, download_id: "download-forged-001", object_key: "private/other-user" }),
    }), env as never);
    expect(forged.status).toBe(400);

    // Twenty-nine downloads commit first. The last credit is raced by two simultaneous requests.
    for (let i = 1; i <= 29; i++) {
      const response = await download("download_e2e_" + String(i).padStart(4, "0"));
      expect(response.status).toBe(200);
      expect(new Uint8Array(await response.arrayBuffer())).toEqual(bodyBytes);
    }
    const duplicate = await download("download_e2e_0001");
    expect(duplicate.status).toBe(409);
    expect((await duplicate.json() as { error: { code: string } }).error.code).toBe("DOWNLOAD_ALREADY_COMPLETED");

    const racing = await Promise.all([
      download("download_e2e_race_A001"),
      download("download_e2e_race_B001"),
    ]);
    expect(racing.map((response) => response.status).sort()).toEqual([200, 403]);
    const winner = racing.find((response) => response.status === 200);
    const loser = racing.find((response) => response.status === 403);
    expect(winner).toBeDefined();
    expect(new Uint8Array(await winner!.arrayBuffer())).toEqual(bodyBytes);
    expect((await loser!.json() as { error: { code: string } }).error.code).toBe("LIMIT_REACHED");

    const rows = await db.prepare(
      "SELECT state,COUNT(*) AS count FROM offline_downloads GROUP BY state ORDER BY state",
    ).all<{ state: string; count: number }>();
    const committed = rows.results.find((row) => row.state === "COMMITTED");
    expect(committed?.count).toBe(30);
    const grant = await db.prepare("SELECT credits_granted FROM offline_lease_grants WHERE grant_id=?")
      .bind("grant_e2e_0001").first<{ credits_granted: number }>();
    expect(grant?.credits_granted).toBe(30);
    console.log(
      "OFFLINE_LEASE_E2E_PASS: device-key HMAC sync + replay denial; 30 unique D1-committed downloads streamed from private local R2; duplicate download_id denied; final-credit race winners=1 denied=1; returned bytes SHA-256/size verified.",
    );
  });
});
