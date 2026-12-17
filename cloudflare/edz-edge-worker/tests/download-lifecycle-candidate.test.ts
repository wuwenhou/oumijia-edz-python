import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import { handleDownloadLifecycleCandidate, LicenseServerError, type DownloadLifecycleDeps, type ReservationDto, type ReservationRequest } from "../src/downloads/lifecycle";
import { signInternalRequest } from "../src/auth/internal-hmac";

const encoder = new TextEncoder();
const sessionSecret = "m3-local-session-signing-secret-32bytes";
const licenseRef = "license_download_e2e";
const deviceHash = "device_download_e2e";
const versionId = "version_download_0001";
const sha = "a".repeat(64);
const objectKey = "edz/sha256/aa/" + sha + ".edz";
const r2Host = "0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com";
const r2Bucket = "oumijia-edz-test";

function b64url(bytes: Uint8Array): string {
  let s = ""; for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}
async function sessionToken(now: number): Promise<string> {
  const claims = { sub: licenseRef, dev: deviceHash, aud: "edz-catalog", iat: now - 1,
    exp: now + 1800, jti: "session_download_e2e", plan: "FREE", kid: "session-test-k1" };
  const payload = b64url(encoder.encode(JSON.stringify(claims, Object.keys(claims).sort())));
  const key = await crypto.subtle.importKey("raw", encoder.encode(sessionSecret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = b64url(new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode("oumj1." + payload))));
  return "oumj1." + payload + "." + sig;
}
class FakeLicenseServer {
  rows = new Map<string, ReservationDto>();
  reserveCalls = 0; getCalls = 0; commitCalls = 0; releaseCalls = 0;
  lastGetSessionToken: string | null = null;
  reservationLifetimeSeconds = 900;
  constructor(private readonly nowSeconds: () => number) {}
  async reserve(input: ReservationRequest): Promise<ReservationDto> {
    this.reserveCalls++;
    const key = input.session_token + "|" + input.idempotency_key;
    let row = this.rows.get(key);
    if (!row) {
      const reservationId = input.idempotency_key === "idem_download_0001"
        ? "res_download_e2e_0001" : "res_" + input.idempotency_key;
      row = { reservation_id: reservationId, state: "RESERVED",
        expires_at: new Date((this.nowSeconds() + this.reservationLifetimeSeconds) * 1000).toISOString(),
        expected_sha256: input.expected_sha256, expected_size_bytes: input.expected_size_bytes };
      this.rows.set(key, row);
    }
    return { ...row };
  }
  async get(id: string, sessionToken: string): Promise<ReservationDto> {
    this.getCalls++;
    this.lastGetSessionToken = sessionToken;
    const row = [...this.rows.values()].find(value => value.reservation_id === id);
    if (!row) throw new Error("UNKNOWN_RESERVATION");
    return { ...row };
  }
  async commit(id: string, input: { session_token:string;sha256:string;size_bytes:number }): Promise<ReservationDto> {
    this.commitCalls++;
    const row = [...this.rows.values()].find(value => value.reservation_id === id)!;
    if (input.sha256 !== row.expected_sha256 || input.size_bytes !== row.expected_size_bytes) throw new Error("HASH_MISMATCH");
    row.state = "COMMITTED"; return { ...row };
  }
  async release(id: string, input: { session_token:string;reason:string }): Promise<ReservationDto> {
    this.releaseCalls++;
    const row = [...this.rows.values()].find(value => value.reservation_id === id)!;
    // Match the Owner-approved Backend contract: terminal states are immutable.
    // Releasing COMMITTED is a successful no-op and never refunds quota.
    if (row.state === "RESERVED") row.state = "RELEASED";
    return { ...row };
  }
}
async function apply(db: { prepare(sql:string):{run():Promise<unknown>} }, sql: string) {
  for (const statement of sql.split(";").map(x=>x.trim()).filter(Boolean)) await db.prepare(statement).run();
}
describe("Direct R2 customer download lifecycle candidate — Miniflare D1 + mocked authorities", () => {
  let mf: Miniflare;
  let db: Awaited<ReturnType<Miniflare["getD1Database"]>>;
  let deps: DownloadLifecycleDeps;
  let ls: FakeLicenseServer;
  let token = "";
  let signCalls = 0;
  const signTtls: number[] = [];
  let deferSigning = false;
  let signedHost = r2Host;
  const now = Math.floor(Date.now() / 1000);
  beforeAll(async () => {
    mf = new Miniflare(convertV4MiniflareOptions({
      script: 'export default { async fetch() { return new Response("ready"); } };',
      modules: true, compatibilityDate: "2026-12-15", d1Databases: { DB: "download-lifecycle-e2e" },
    }));
    db = await mf.getD1Database("DB");
    await apply(db, [
      "CREATE TABLE catalog_artifacts(catalog_artifact_id TEXT PRIMARY KEY,filename_original TEXT NOT NULL,lifecycle_state TEXT NOT NULL)",
      "CREATE TABLE artifact_versions(version_id TEXT PRIMARY KEY,catalog_artifact_id TEXT NOT NULL,blob_id TEXT NOT NULL,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,version_state TEXT NOT NULL)",
      "CREATE TABLE blob_objects(blob_id TEXT PRIMARY KEY,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,object_key TEXT NOT NULL,object_state TEXT NOT NULL,verified_sha256 TEXT,verified_size_bytes INTEGER)",
      "CREATE TABLE source_locations(version_id TEXT NOT NULL,availability_state TEXT NOT NULL)",
      "CREATE VIEW v_catalog_searchable AS SELECT ca.catalog_artifact_id,av.version_id,'product_download_01' AS product_id FROM catalog_artifacts ca JOIN artifact_versions av ON av.catalog_artifact_id=ca.catalog_artifact_id WHERE ca.lifecycle_state='ACTIVE' AND av.version_state='ACTIVE'",
      "CREATE VIEW v_catalog_downloadable AS SELECT ca.catalog_artifact_id,av.version_id,'product_download_01' AS product_id FROM catalog_artifacts ca JOIN artifact_versions av ON av.catalog_artifact_id=ca.catalog_artifact_id JOIN blob_objects b ON b.blob_id=av.blob_id WHERE ca.lifecycle_state='ACTIVE' AND av.version_state='ACTIVE' AND b.object_state='AVAILABLE' AND b.verified_sha256=av.sha256 AND b.verified_size_bytes=av.size_bytes",
      "CREATE TABLE customer_download_reservations(download_id TEXT PRIMARY KEY,reservation_id TEXT NOT NULL UNIQUE,license_ref TEXT NOT NULL,device_hash TEXT NOT NULL,version_id TEXT NOT NULL,idempotency_key TEXT NOT NULL,expected_sha256 TEXT NOT NULL,expected_size_bytes INTEGER NOT NULL,filename TEXT NOT NULL,state TEXT NOT NULL,expires_at TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,committed_sha256 TEXT,committed_size_bytes INTEGER,UNIQUE(license_ref,idempotency_key))",
    ].join(";"));
    await db.prepare("INSERT INTO catalog_artifacts VALUES(?,?,?)").bind("artifact_download_01","sample.edz","ACTIVE").run();
    await db.prepare("INSERT INTO blob_objects VALUES(?,?,?,?,?,?,?)").bind("blob_download_01",sha,1234,objectKey,"AVAILABLE",sha,1234).run();
    await db.prepare("INSERT INTO artifact_versions VALUES(?,?,?,?,?,?)").bind(versionId,"artifact_download_01","blob_download_01",sha,1234,"ACTIVE").run();
    token = await sessionToken(now);
    ls = new FakeLicenseServer(() => now);
    deps = {
      db, resolveSessionKey: (kid) => kid === "session-test-k1" ? sessionSecret : null,
      licenseServer: ls,
      nowSeconds: () => now,
      nowIso: () => new Date(now * 1000).toISOString(),
      expectedR2Host: r2Host,
      expectedR2BucketName: r2Bucket,
      signUrl: async (_sha, ttl) => {
        signCalls++;
        signTtls.push(ttl);
        if (deferSigning) return null;
        return { url: "https://" + signedHost + "/" + r2Bucket + "/" + objectKey + "?X-Amz-Signature=TEST",
          method: "GET", expires_at: new Date((now + Math.min(ttl, 240)) * 1000).toISOString(), required_headers: {} };
      },
      isClientSupported: () => true,
    };
  });
  afterAll(async () => { await mf?.dispose(); });
  const headers = (idem:string) => ({
    Authorization: "Bearer " + token, "X-OUMIJIA-Catalog-Client-Version": "1.2.3.4",
    "Idempotency-Key": idem, "Content-Type": "application/json",
  });
  it("rejects oversized or malformed create Content-Length before reserving", async () => {
    const before = ls.reserveCalls;
    const oversized = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",
      headers:{...headers("idem_download_oversized_length"), "Content-Length":"2049"},
      body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(oversized.status).toBe(413);
    expect((await oversized.json() as {error:{code:string}}).error.code).toBe("INVALID_REQUEST");

    const malformed = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",
      headers:{...headers("idem_download_malformed_length"), "Content-Length":"2e3"},
      body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(malformed.status).toBe(413);
    expect((await malformed.json() as {error:{code:string}}).error.code).toBe("INVALID_REQUEST");
    expect(ls.reserveCalls).toBe(before);
  });

  it("enforces the actual create body byte limit when Content-Length is absent", async () => {
    const request = new Request("https://edge.test/api/v1/downloads", {
      method:"POST",
      headers:headers("idem_download_stream_oversized"),
      body:" ".repeat(2049),
    });
    expect(request.headers.get("content-length")).toBeNull();
    const before = ls.reserveCalls;
    const response = await handleDownloadLifecycleCandidate(request,deps);
    expect(response.status).toBe(413);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("INVALID_REQUEST");
    expect(ls.reserveCalls).toBe(before);
  });

  it("creates one reservation and signs a direct R2 URL only after the reservation succeeds", async () => {
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_0001"),body:JSON.stringify({version_id:versionId}),
    }),deps);
    const payload = await response.json() as {data:Record<string,unknown>;error:unknown};
    expect(response.status).toBe(201);
    expect(payload.error).toBeNull();
    expect(payload.data.download_id).toBe("res_download_e2e_0001");
    expect(payload.data.state).toBe("DOWNLOADING");
    expect(String(payload.data.url)).toContain(r2Host);
    expect(signTtls[0]).toBe(300);
    expect(payload.data.url_expires_at).toBe(new Date((now + 240) * 1000).toISOString());
    expect(ls.reserveCalls).toBe(1);
    expect(signCalls).toBe(1);
  });
  it("enforces the actual commit body byte limit when Content-Length is absent", async () => {
    const request = new Request("https://edge.test/api/v1/downloads/res_download_e2e_0001/commit", {
      method:"POST",
      headers:{
        Authorization:"Bearer "+token,
        "X-OUMIJIA-Catalog-Client-Version":"1.2.3.4",
        "Content-Type":"application/json",
      },
      body:" ".repeat(1025),
    });
    expect(request.headers.get("content-length")).toBeNull();
    const before = ls.commitCalls;
    const response = await handleDownloadLifecycleCandidate(request,deps);
    expect(response.status).toBe(413);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("INVALID_REQUEST");
    expect(ls.commitCalls).toBe(before);
  });

  it("rejects oversized commit Content-Length before committing quota", async () => {
    const before = ls.commitCalls;
    const response = await handleDownloadLifecycleCandidate(new Request(
      "https://edge.test/api/v1/downloads/res_download_e2e_0001/commit", {
        method:"POST",
        headers:{
          Authorization:"Bearer "+token,
          "X-OUMIJIA-Catalog-Client-Version":"1.2.3.4",
          "Content-Type":"application/json",
          "Content-Length":"1025",
        },
        body:JSON.stringify({sha256:sha,size_bytes:1234}),
      }),deps);
    expect(response.status).toBe(413);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("INVALID_REQUEST");
    expect(ls.commitCalls).toBe(before);
  });

  it("replays the same idempotency key without creating a second reservation", async () => {
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_0001"),body:JSON.stringify({version_id:versionId}),
    }),deps);
    const payload = await response.json() as {data:Record<string,unknown>};
    expect(response.status).toBe(200);
    expect(payload.data.download_id).toBe("res_download_e2e_0001");
    expect(ls.reserveCalls).toBe(2); // same idempotent License Server key, never a second reservation
    expect(signCalls).toBe(2);
  });
  it("refreshes a signed URL through GET under the same reservation", async () => {
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/res_download_e2e_0001", {
      method:"GET",headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4"},
    }),deps);
    const payload = await response.json() as {data:Record<string,unknown>};
    expect(response.status).toBe(200);
    expect(payload.data.download_id).toBe("res_download_e2e_0001");
    expect(ls.reserveCalls).toBe(2); // GET polling must not replay POST reserve.
    expect(ls.getCalls).toBe(1);
    expect(ls.lastGetSessionToken).toBe(token);
  });
  it("commits only after the exact expected SHA and byte size are reported", async () => {
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/res_download_e2e_0001/commit", {
      method:"POST",headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4","Content-Type":"application/json"},
      body:JSON.stringify({sha256:sha,size_bytes:1234}),
    }),deps);
    expect(response.status).toBe(200);
    expect((await response.json() as {data:{state:string}}).data.state).toBe("COMMITTED");
    expect(ls.commitCalls).toBe(1);
  });
  it("release after COMMITTED is an idempotent 200 no-op and repairs a stale D1 mirror", async () => {
    const idem = "idem_download_release_committed";
    const create = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers(idem),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(create.status).toBe(201);
    const id = "res_" + idem;

    const commit = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id + "/commit", {
      method:"POST",
      headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4","Content-Type":"application/json"},
      body:JSON.stringify({sha256:sha,size_bytes:1234}),
    }),deps);
    expect(commit.status).toBe(200);
    expect((await commit.json() as {data:{state:string}}).data.state).toBe("COMMITTED");

    // Simulate the Worker having received the Backend commit but failing before
    // its D1 mirror update. A later release response must repair, not downgrade,
    // the local mirror using the License Server's authoritative terminal DTO.
    await db.prepare(
      "UPDATE customer_download_reservations SET state='DOWNLOADING',committed_sha256=NULL,committed_size_bytes=NULL WHERE download_id=?",
    ).bind(id).run();

    const releaseCallsBefore = ls.releaseCalls;
    for (let attempt = 0; attempt < 2; attempt++) {
      const release = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id, {
        method:"DELETE",headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4"},
      }),deps);
      const payload = await release.json() as {data:{download_id:string;state:string};error:unknown};
      expect(release.status).toBe(200);
      expect(payload.error).toBeNull();
      expect(payload.data).toMatchObject({download_id:id,state:"COMMITTED"});
    }
    expect(ls.releaseCalls).toBe(releaseCallsBefore + 2);

    const backendRow = [...ls.rows.values()].find(value => value.reservation_id === id);
    expect(backendRow?.state).toBe("COMMITTED");
    const mirror = await db.prepare(
      "SELECT state,committed_sha256,committed_size_bytes FROM customer_download_reservations WHERE download_id=?",
    ).bind(id).first<{state:string;committed_sha256:string|null;committed_size_bytes:number|null}>();
    expect(mirror).toEqual({state:"COMMITTED",committed_sha256:sha,committed_size_bytes:1234});
  });

  it("maps Backend RESERVATION_EXPIRED to public HTTP 410 even when its adapter reports 409", async () => {
    const idem = "idem_download_commit_expired_mapping";
    const create = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers(idem),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(create.status).toBe(201);
    const id = "res_" + idem;

    const originalCommit = ls.commit.bind(ls);
    ls.commit = async () => { throw new LicenseServerError("RESERVATION_EXPIRED", 409); };
    try {
      const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id + "/commit", {
        method:"POST",
        headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4","Content-Type":"application/json"},
        body:JSON.stringify({sha256:sha,size_bytes:1234}),
      }),deps);
      expect(response.status).toBe(410);
      expect((await response.json() as {error:{code:string}}).error.code).toBe("RESERVATION_EXPIRED");
    } finally {
      ls.commit = originalCommit;
    }
  });

  it("fails closed when a legacy Backend rejects release after COMMITTED", async () => {
    const idem = "idem_download_legacy_committed_release";
    const create = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers(idem),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(create.status).toBe(201);
    const id = "res_" + idem;

    const commit = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id + "/commit", {
      method:"POST",
      headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4","Content-Type":"application/json"},
      body:JSON.stringify({sha256:sha,size_bytes:1234}),
    }),deps);
    expect(commit.status).toBe(200);

    const originalRelease = ls.release.bind(ls);
    ls.release = async () => { throw new LicenseServerError("CANNOT_RELEASE_COMMITTED", 409); };
    try {
      const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id, {
        method:"DELETE",headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4"},
      }),deps);
      expect(response.status).toBe(502);
      expect((await response.json() as {error:{code:string}}).error.code).toBe("LICENSE_SERVER_CONTRACT_MISMATCH");
    } finally {
      ls.release = originalRelease;
    }
  });

  it("shortens URL TTL to remain strictly inside reservation expiry", async () => {
    ls.reservationLifetimeSeconds = 90;
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_short"),body:JSON.stringify({version_id:versionId}),
    }),deps);
    const payload = await response.json() as {data:Record<string,unknown>};
    expect(response.status).toBe(201);
    expect(signTtls[signTtls.length - 1]).toBe(89);
    expect(Date.parse(String(payload.data.url_expires_at))).toBeLessThan(Date.parse(String(payload.data.expires_at)));
    ls.reservationLifetimeSeconds = 900;
  });

  it("does not sign URLs when reservation has less than the minimum safe lifetime", async () => {
    ls.reservationLifetimeSeconds = 20;
    const before = signCalls;
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_expiring"),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(response.status).toBe(409);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("RESERVATION_EXPIRING");
    expect(signCalls).toBe(before);
    ls.reservationLifetimeSeconds = 900;
  });

  it("rejects a signed URL from a different R2 account host", async () => {
    signedHost = "attacker.r2.cloudflarestorage.com";
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_wrong_host"),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(response.status).toBe(502);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("R2_URL_POLICY");
    signedHost = r2Host;
  });

  it("returns 202 only for explicit URL deferral and recovers by GET under the same ID", async () => {
    deferSigning = true;
    const create = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_deferred"),body:JSON.stringify({version_id:versionId}),
    }),deps);
    const deferred = await create.json() as {data:Record<string,unknown>};
    expect(create.status).toBe(202);
    expect(deferred.data.state).toBe("RESERVED");
    expect(deferred.data.url).toBeNull();
    const id = String(deferred.data.download_id);
    deferSigning = false;
    const refresh = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id, {
      method:"GET",headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4"},
    }),deps);
    const refreshed = await refresh.json() as {data:Record<string,unknown>};
    expect(refresh.status).toBe(200);
    expect(refreshed.data.download_id).toBe(id);
    expect(refreshed.data.state).toBe("DOWNLOADING");
  });

  it("does not convert R2 signing errors into a deferred reservation", async () => {
    const original = deps.signUrl;
    deps.signUrl = async () => { throw new Error("synthetic R2 configuration failure"); };
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_sign_error"),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(response.status).toBe(503);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("R2_SIGNING_UNAVAILABLE");
    deps.signUrl = original;
  });

  it("returns NOT_FOUND for an unknown version before reserving quota", async () => {
    const before = ls.reserveCalls;
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_missing_version"),body:JSON.stringify({version_id:"version_missing_0001"}),
    }),deps);
    expect(response.status).toBe(404);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("NOT_FOUND");
    expect(ls.reserveCalls).toBe(before);
  });

  it("returns NOT_DOWNLOADABLE for a known but non-searchable version before reserving quota", async () => {
    await db.prepare("INSERT INTO catalog_artifacts VALUES(?,?,?)")
      .bind("artifact_withdrawn_01","withdrawn.edz","WITHDRAWN").run();
    await db.prepare("INSERT INTO artifact_versions VALUES(?,?,?,?,?,?)")
      .bind("version_withdrawn_01","artifact_withdrawn_01","blob_download_01",sha,1234,"ACTIVE").run();
    const before = ls.reserveCalls;
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_withdrawn"),body:JSON.stringify({version_id:"version_withdrawn_01"}),
    }),deps);
    expect(response.status).toBe(409);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("NOT_DOWNLOADABLE");
    expect(ls.reserveCalls).toBe(before);
  });

  it("returns CACHE_PENDING for a searchable version with a recoverable source before reserving quota", async () => {
    await db.prepare("INSERT INTO catalog_artifacts VALUES(?,?,?)")
      .bind("artifact_pending_01","pending.edz","ACTIVE").run();
    await db.prepare("INSERT INTO blob_objects VALUES(?,?,?,?,?,?,?)")
      .bind("blob_pending_01",sha,1234,objectKey,"UPLOAD_PENDING",null,null).run();
    await db.prepare("INSERT INTO artifact_versions VALUES(?,?,?,?,?,?)")
      .bind("version_pending_01","artifact_pending_01","blob_pending_01",sha,1234,"ACTIVE").run();
    await db.prepare("INSERT INTO source_locations VALUES(?,?)").bind("version_pending_01","AVAILABLE").run();
    const before = ls.reserveCalls;
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_pending"),body:JSON.stringify({version_id:"version_pending_01"}),
    }),deps);
    expect(response.status).toBe(503);
    expect((await response.json() as {error:{code:string;retryable:boolean}}).error).toMatchObject({code:"CACHE_PENDING",retryable:true});
    expect(ls.reserveCalls).toBe(before);
  });

  it("returns NOT_DOWNLOADABLE for a searchable version with no verified cache or recoverable source", async () => {
    await db.prepare("INSERT INTO catalog_artifacts VALUES(?,?,?)")
      .bind("artifact_unavailable_01","unavailable.edz","ACTIVE").run();
    await db.prepare("INSERT INTO blob_objects VALUES(?,?,?,?,?,?,?)")
      .bind("blob_unavailable_01",sha,1234,objectKey,"ABSENT",null,null).run();
    await db.prepare("INSERT INTO artifact_versions VALUES(?,?,?,?,?,?)")
      .bind("version_unavailable_01","artifact_unavailable_01","blob_unavailable_01",sha,1234,"ACTIVE").run();
    await db.prepare("INSERT INTO source_locations VALUES(?,?)").bind("version_unavailable_01","MISSING").run();
    const before = ls.reserveCalls;
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_unavailable"),body:JSON.stringify({version_id:"version_unavailable_01"}),
    }),deps);
    expect(response.status).toBe(409);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("NOT_DOWNLOADABLE");
    expect(ls.reserveCalls).toBe(before);
  });

  it("reconciles a committed License Server reservation into the D1 mirror on GET", async () => {
    const idem = "idem_download_terminal_commit";
    const create = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers(idem),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(create.status).toBe(201);
    const id = "res_" + idem;
    const reservation = [...ls.rows.values()].find(value => value.reservation_id === id)!;
    reservation.state = "COMMITTED";
    // Simulate a stale Worker mirror whose local expiry elapsed after the
    // Backend had already committed successfully.
    await db.prepare(
      "UPDATE customer_download_reservations SET expires_at=? WHERE download_id=?",
    ).bind("2000-01-01T00:00:00.000Z", id).run();

    const refresh = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id, {
      method:"GET",headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4"},
    }),deps);
    expect(refresh.status).toBe(200);
    expect((await refresh.json() as {data:{state:string}}).data.state).toBe("COMMITTED");
    const mirror = await db.prepare(
      "SELECT state,committed_sha256,committed_size_bytes FROM customer_download_reservations WHERE download_id=?",
    ).bind(id).first<{state:string;committed_sha256:string|null;committed_size_bytes:number|null}>();
    expect(mirror).toEqual({state:"COMMITTED",committed_sha256:sha,committed_size_bytes:1234});
  });

  it("reconciles a released License Server reservation into the D1 mirror on GET", async () => {
    const idem = "idem_download_terminal_release";
    const create = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers(idem),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(create.status).toBe(201);
    const id = "res_" + idem;
    const reservation = [...ls.rows.values()].find(value => value.reservation_id === id)!;
    reservation.state = "RELEASED";

    const refresh = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id, {
      method:"GET",headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4"},
    }),deps);
    expect(refresh.status).toBe(409);
    expect((await refresh.json() as {error:{code:string}}).error.code).toBe("RESERVATION_NOT_ACTIVE");
    const mirror = await db.prepare(
      "SELECT state FROM customer_download_reservations WHERE download_id=?",
    ).bind(id).first<{state:string}>();
    expect(mirror?.state).toBe("RELEASED");
  });

  it("reconciles an expired License Server reservation into the D1 mirror on GET", async () => {
    const idem = "idem_download_terminal_expired";
    const create = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers(idem),body:JSON.stringify({version_id:versionId}),
    }),deps);
    expect(create.status).toBe(201);
    const id = "res_" + idem;
    const reservation = [...ls.rows.values()].find(value => value.reservation_id === id)!;
    reservation.state = "EXPIRED";

    const refresh = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads/" + id, {
      method:"GET",headers:{Authorization:"Bearer "+token,"X-OUMIJIA-Catalog-Client-Version":"1.2.3.4"},
    }),deps);
    expect(refresh.status).toBe(410);
    expect((await refresh.json() as {error:{code:string}}).error.code).toBe("RESERVATION_EXPIRED");
    const mirror = await db.prepare(
      "SELECT state FROM customer_download_reservations WHERE download_id=?",
    ).bind(id).first<{state:string}>();
    expect(mirror?.state).toBe("EXPIRED");
  });

  it("fails closed when a reservation's idempotency key is reused for a different version", async () => {
    await db.prepare("INSERT INTO artifact_versions VALUES(?,?,?,?,?,?)").bind("version_download_0002","artifact_download_01","blob_download_01",sha,1234,"ACTIVE").run();
    const response = await handleDownloadLifecycleCandidate(new Request("https://edge.test/api/v1/downloads", {
      method:"POST",headers:headers("idem_download_0001"),body:JSON.stringify({version_id:"version_download_0002"}),
    }),deps);
    expect(response.status).toBe(409);
    expect((await response.json() as {error:{code:string}}).error.code).toBe("IDEMPOTENCY_CONFLICT");
  });
});
