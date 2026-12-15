import { readFileSync } from "node:fs";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import worker from "../src/index";
import { canonicalInternalHmacInput } from "../src/auth/internal-hmac";
import { canonicalJson } from "../src/offline-lease/protocol";

const encoder = new TextEncoder();
const secret = "m3-device-key-test-secret-at-least-32-bytes";
const kid = "backend-test-k1";
const path = "/internal/v1/device-keys/events";
const licenseId = "license_device_event_e2e";
const deviceHash = "device_hash_event_e2e";
const publicKey1 = "a".repeat(64);
const publicKey2 = "b".repeat(64);

async function hex(bytes: ArrayBuffer | Uint8Array): Promise<string> {
  const value = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  return [...value].map((v) => v.toString(16).padStart(2, "0")).join("");
}
async function eventId(action: "ENROLL" | "REVOKE", publicKey: string | null, revision: number): Promise<string> {
  const identity = { license_id: licenseId, device_hash: deviceHash, action, public_key_hex: publicKey, revision };
  return "dk_" + (await hex(await crypto.subtle.digest("SHA-256", encoder.encode(canonicalJson(identity))))).slice(0, 32);
}
async function signRequest(body: string, nonce: string, timestamp = Math.floor(Date.now() / 1000), useBadSignature = false) {
  const bodyBytes = encoder.encode(body);
  const digest = await hex(await crypto.subtle.digest("SHA-256", bodyBytes));
  const canonical = canonicalInternalHmacInput("POST", path, String(timestamp), nonce, digest);
  const key = await crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const signature = useBadSignature ? "0".repeat(64) : await hex(await crypto.subtle.sign("HMAC", key, canonical));
  return new Headers({
    "Content-Type": "application/json",
    "X-OUMIJIA-Kid": kid,
    "X-OUMIJIA-Timestamp": String(timestamp),
    "X-OUMIJIA-Nonce": nonce,
    "X-OUMIJIA-Signature": signature,
  });
}
async function send(body: string, nonce: string, options: { timestamp?: number; bad?: boolean } = {}) {
  const headers = await signRequest(body, nonce, options.timestamp, options.bad);
  return worker.fetch(new Request("https://edge.test" + path, { method: "POST", headers, body }), env as never);
}
function batch(event: Record<string, unknown>): string {
  return JSON.stringify({ schema_version: 1, events: [event] });
}
function event(action: "ENROLL" | "REVOKE", publicKey: string | null, revision: number, id: string) {
  return {
    event_id: id, license_id: licenseId, device_hash: deviceHash, action,
    public_key_hex: publicKey, revision,
  };
}
async function applySqlStatements(db: { prepare(sql: string): { run(): Promise<unknown> } }, source: string): Promise<void> {
  const statements = source.split("\n").filter((line) => !line.trimStart().startsWith("--"))
    .join("\n").split(";").map((statement) => statement.trim()).filter(Boolean);
  for (const statement of statements) await db.prepare(statement).run();
}
let mf: Miniflare;
let db: Awaited<ReturnType<Miniflare["getD1Database"]>>;
let env: Record<string, unknown>;

describe("Backend device-key batch inbox — Miniflare D1", () => {
  beforeAll(async () => {
    mf = new Miniflare(convertV4MiniflareOptions({
      script: 'export default { async fetch() { return new Response("miniflare-ready"); } };',
      modules: true, compatibilityDate: "2026-12-15",
      d1Databases: { DB: "oumijia-device-key-events-e2e" },
    }));
    db = await mf.getD1Database("DB");
    const migration3 = readFileSync(new URL("../migrations/0003_internal_request_nonces.sql", import.meta.url), "utf8");
    const migration4 = readFileSync(new URL("../migrations/0004_offline_lease.sql", import.meta.url), "utf8");
    const migration5 = readFileSync(new URL("../migrations/0005_device_key_events.sql", import.meta.url), "utf8");
    await applySqlStatements(db, migration3);
    await applySqlStatements(db, migration4);
    await applySqlStatements(db, migration5);
    env = { DB: db, INTERNAL_HMAC_KEYS_JSON: JSON.stringify({ [kid]: secret }) };
  });
  afterAll(async () => { await mf?.dispose(); });

  it("verifies the shared Backend HMAC known-answer vector exactly", async () => {
    const vector = JSON.parse(readFileSync(new URL("./fixtures/device_key_outbox_hmac_v1.json", import.meta.url), "utf8"));
    const body = encoder.encode(vector.body_utf8);
    const digest = await hex(await crypto.subtle.digest("SHA-256", body));
    expect(digest).toBe(vector.body_sha256_hex);
    expect(new TextDecoder().decode(canonicalInternalHmacInput(
      vector.method, vector.path, String(vector.timestamp), vector.nonce, digest,
    ))).toBe(vector.canonical_input_utf8);
    const key = await crypto.subtle.importKey("raw", Uint8Array.from(vector.test_key_hex.match(/.{2}/g).map((p: string) => parseInt(p, 16))),
      { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    expect(await hex(await crypto.subtle.sign("HMAC", key, canonicalInternalHmacInput(
      vector.method, vector.path, String(vector.timestamp), vector.nonce, digest,
    )))).toBe(vector.signature_hex);
  });

  it("matches Backend event identity with the authenticated license binding", async () => {
    expect(await eventId("ENROLL", publicKey1, 1)).toBe("dk_8eff7592ae98c742b9d05af8d2048f48");
  });

  it("applies ENROLL once and returns stable APPLIED/DUPLICATE ACKs", async () => {
    const id = await eventId("ENROLL", publicKey1, 1);
    const body = batch(event("ENROLL", publicKey1, 1, id));
    const applied = await send(body, "device-event-enroll-001");
    expect(applied.status).toBe(200);
    const payload = await applied.json() as { data: { acks: Array<{ ack_event_id: string; status: string; worker_key_id: string }> }; error: unknown };
    expect(payload.error).toBeNull();
    expect(payload.data.acks).toEqual([{ ack_event_id: id, status: "APPLIED", worker_key_id: expect.stringMatching(/^wk_[0-9a-f]{16}$/) }]);
    const duplicate = await send(body, "device-event-enroll-002");
    const duplicatePayload = await duplicate.json() as { data: { acks: Array<{ status: string }> } };
    expect(duplicatePayload.data.acks[0].status).toBe("DUPLICATE");
    const row = await db.prepare("SELECT revision,public_key_hex,revoked_at FROM offline_device_keys WHERE license_id=? AND device_hash=?")
      .bind(licenseId, deviceHash).first<{ revision: number; public_key_hex: string; revoked_at: number | null }>();
    expect(row).toEqual({ revision: 1, public_key_hex: publicKey1, revoked_at: null });
  });

  it("rejects a second event for the same device revision with a different identity", async () => {
    const id = await eventId("ENROLL", publicKey2, 1);
    const response = await send(batch(event("ENROLL", publicKey2, 1, id)), "device-event-rev-conflict");
    const payload = await response.json() as { data: { acks: Array<{ status: string }> } };
    expect(response.status).toBe(200);
    expect(payload.data.acks[0].status).toBe("CONFLICT");
  });

  it("applies a strictly increasing key replacement revision", async () => {
    const id = await eventId("ENROLL", publicKey2, 2);
    const response = await send(batch(event("ENROLL", publicKey2, 2, id)), "device-event-replace-002");
    const payload = await response.json() as { data: { acks: Array<{ status: string }> } };
    expect(response.status).toBe(200);
    expect(payload.data.acks[0].status).toBe("APPLIED");
    const row = await db.prepare("SELECT revision,public_key_hex,revoked_at FROM offline_device_keys WHERE license_id=? AND device_hash=?")
      .bind(licenseId, deviceHash).first<{ revision: number; public_key_hex: string; revoked_at: number | null }>();
    expect(row).toEqual({ revision: 2, public_key_hex: publicKey2, revoked_at: null });
  });

  it("revokes the device key and blocks its existing active grants", async () => {
    const grantNow = Math.floor(Date.now() / 1000);
    await db.prepare(
      "INSERT INTO offline_lease_grants(grant_id,lease_id,license_id,device_hash,plan,period_start,period_end,period_index,credits_granted,issued_at,expires_at,state,registered_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
    ).bind("grant_device_revoke_01", "lease_device_revoke_01", licenseId, deviceHash,
      "FREE", grantNow - 100, grantNow + 86400, 0, 30, grantNow - 10, grantNow + 3600, "ACTIVE", grantNow).run();
    const id = await eventId("REVOKE", null, 3);
    const requestStartedAt = Math.floor(Date.now() / 1000);
    const response = await send(batch(event("REVOKE", null, 3, id)), "device-event-revoke-003");
    const responseFinishedAt = Math.floor(Date.now() / 1000);
    const payload = await response.json() as { data: { acks: Array<{ status: string }> } };
    expect(response.status).toBe(200);
    expect(payload.data.acks[0].status).toBe("APPLIED");
    const key = await db.prepare("SELECT revision,revoked_at FROM offline_device_keys WHERE license_id=? AND device_hash=?")
      .bind(licenseId, deviceHash).first<{ revision: number; revoked_at: number | null }>();
    const grant = await db.prepare("SELECT state FROM offline_lease_grants WHERE grant_id=?")
      .bind("grant_device_revoke_01").first<{ state: string }>();
    expect(key?.revision).toBe(3);
    expect(key?.revoked_at).toBeGreaterThanOrEqual(requestStartedAt);
    expect(key?.revoked_at).toBeLessThanOrEqual(responseFinishedAt);
    expect(grant?.state).toBe("REVOKED");
  });

  it("fails closed on malformed body, wrong HMAC, unknown KID, stale timestamp and nonce replay", async () => {
    const malformed = await send("{not-json", "device-event-malformed-01");
    expect(malformed.status).toBe(400);
    expect((await malformed.json() as { error: { code: string } }).error.code).toBe("INVALID_DEVICE_KEY_BATCH");

    const badMacHeaders = await signRequest("{}", "device-event-bad-mac-01", undefined, true);
    const badMac = await worker.fetch(new Request("https://edge.test" + path, { method: "POST", headers: badMacHeaders, body: "{}" }), env as never);
    expect(badMac.status).toBe(401);

    const stale = await send("{}", "device-event-stale-001", { timestamp: Math.floor(Date.now() / 1000) - 1000 });
    expect(stale.status).toBe(401);
    expect((await stale.json() as { error: { code: string } }).error.code).toBe("UNAUTHORIZED_STALE");

    const unknownKid = await signRequest("{}", "device-event-unknown-kid", Math.floor(Date.now() / 1000));
    unknownKid.set("X-OUMIJIA-Kid", "not-configured");
    const unknown = await worker.fetch(new Request("https://edge.test" + path, { method: "POST", headers: unknownKid, body: "{}" }), env as never);
    expect(unknown.status).toBe(401);

    const replayHeaders = await signRequest("{}", "device-event-replay-001");
    const first = await worker.fetch(new Request("https://edge.test" + path, { method: "POST", headers: replayHeaders, body: "{}" }), env as never);
    expect(first.status).toBe(400);
    const replay = await worker.fetch(new Request("https://edge.test" + path, { method: "POST", headers: replayHeaders, body: "{}" }), env as never);
    expect(replay.status).toBe(401);
    expect((await replay.json() as { error: { code: string } }).error.code).toBe("UNAUTHORIZED_REPLAY");
  });

  it("requires KID-bound service authentication and validates event IDs and license binding", async () => {
    const noKidHeaders = await signRequest("{}", "device-event-no-kid");
    noKidHeaders.delete("X-OUMIJIA-Kid");
    const noKid = await worker.fetch(new Request("https://edge.test" + path, { method: "POST", headers: noKidHeaders, body: "{}" }), env as never);
    expect(noKid.status).toBe(401);
    const wrongId = { ...event("ENROLL", publicKey1, 4, "dk_" + "0".repeat(32)) };
    const response = await send(batch(wrongId), "device-event-id-mismatch");
    const payload = await response.json() as { data: { acks: Array<{ status: string }> } };
    expect(response.status).toBe(200);
    expect(payload.data.acks[0].status).toBe("CONFLICT");
    const missingLicense = { event_id: wrongId.event_id, device_hash: deviceHash, action: "ENROLL",
      public_key_hex: publicKey1, revision: 4 };
    const invalid = await send(batch(missingLicense), "device-event-no-license");
    expect(invalid.status).toBe(400);
  });
});
