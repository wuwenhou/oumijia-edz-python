import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { fileURLToPath } from "node:url";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import worker from "../src/index";

const sha = "a".repeat(64);
const sizeBytes = 1234;
const versionId = "version_http_e2e_0001";
const objectKey = "edz/sha256/aa/" + sha + ".edz";
const accountId = "0123456789abcdef0123456789abcdef";
const bucketName = "oumijia-http-test";
const clientVersion = "1.2.3.4";
// The default CI pin is the pre-Owner-decision Backend baseline. Turn this on
// only after the workflow checks out the Backend commit that implements row 5.
const committedReleaseContractEnabled = process.env.OUMIJIA_BACKEND_COMMITTED_RELEASE_V1 === "true";

type BackendBootstrap = { port: number; license_ref: string; license_key: string; device_id: string };
type BackendProcess = {
  child: ChildProcessWithoutNullStreams;
  bootstrap: BackendBootstrap;
  stop: () => Promise<void>;
};

async function startPythonLicenseServer(): Promise<BackendProcess> {
  const backendRoot = process.env.OUMIJIA_BACKEND_REF_ROOT;
  if (!backendRoot) throw new Error("OUMIJIA_BACKEND_REF_ROOT is required for the real HTTP integration test.");
  const repoRoot = backendRoot;
  const fixturePath = fileURLToPath(new URL("./fixtures/license_server_http_fixture.py", import.meta.url));
  const child = spawn("python3", [fixturePath], {
    cwd: repoRoot,
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env,
      PYTHONUNBUFFERED: "1",
      PYTHONPATH: [backendRoot, process.env.PYTHONPATH].filter(Boolean).join(process.platform === "win32" ? ";" : ":"),
    },
  });

  let stderr = "";
  child.stderr.on("data", (chunk: Buffer) => {
    stderr = (stderr + chunk.toString("utf8")).slice(-4000);
  });

  const bootstrap = await new Promise<BackendBootstrap>((resolve, reject) => {
    let settled = false;
    let stdout = "";
    const timeout = setTimeout(() => {
      if (settled) return;
      settled = true;
      child.kill("SIGTERM");
      reject(new Error("Local Python License Server did not become ready within 15 seconds. " + stderr));
    }, 15000);

    child.once("error", (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      reject(new Error("Unable to start python3 License Server fixture: " + error.message));
    });
    child.once("exit", (code) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      reject(new Error("Python License Server exited before readiness (code " + code + "). " + stderr));
    });
    child.stdout.on("data", (chunk: Buffer) => {
      if (settled) return;
      stdout += chunk.toString("utf8");
      const newline = stdout.indexOf("\n");
      if (newline < 0) return;
      try {
        const value = JSON.parse(stdout.slice(0, newline)) as BackendBootstrap;
        if (!Number.isInteger(value.port) || value.port <= 0 || !value.license_ref ||
            !value.license_key || !value.device_id) {
          throw new Error("Invalid local License Server bootstrap response.");
        }
        settled = true;
        clearTimeout(timeout);
        resolve(value);
      } catch (error) {
        settled = true;
        clearTimeout(timeout);
        reject(error);
      }
    });
  });

  return {
    child,
    bootstrap,
    stop: async () => {
      if (child.exitCode !== null || child.signalCode !== null) return;
      child.kill("SIGTERM");
      await new Promise<void>((resolve) => child.once("exit", () => resolve()));
    },
  };
}

async function applySql(db: { prepare(sql: string): { run(): Promise<unknown> } }, statements: string[]) {
  for (const statement of statements) await db.prepare(statement).run();
}

describe.skipIf(!process.env.OUMIJIA_BACKEND_REF_ROOT)(
  "Worker ↔ Python License Server real HTTP integration — local only", () => {
  let mf: Miniflare;
  let db: Awaited<ReturnType<Miniflare["getD1Database"]>>;
  let backend: BackendProcess;
  let workerEnv: Record<string, unknown>;
  let customerSessionToken = "";

  beforeAll(async () => {
    backend = await startPythonLicenseServer();
    mf = new Miniflare(convertV4MiniflareOptions({
      script: 'export default { async fetch() { return new Response("ready"); } };',
      modules: true,
      compatibilityDate: "2026-12-15",
      d1Databases: { DB: "worker-license-http-integration" },
    }));
    db = await mf.getD1Database("DB");

    await applySql(db, [
      "CREATE TABLE catalog_artifacts(catalog_artifact_id TEXT PRIMARY KEY,filename_original TEXT NOT NULL,lifecycle_state TEXT NOT NULL)",
      "CREATE TABLE artifact_versions(version_id TEXT PRIMARY KEY,catalog_artifact_id TEXT NOT NULL,blob_id TEXT NOT NULL,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,version_state TEXT NOT NULL)",
      "CREATE TABLE blob_objects(blob_id TEXT PRIMARY KEY,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,object_key TEXT NOT NULL,object_state TEXT NOT NULL,verified_sha256 TEXT,verified_size_bytes INTEGER)",
      "CREATE TABLE source_locations(version_id TEXT NOT NULL,availability_state TEXT NOT NULL)",
      "CREATE VIEW v_catalog_searchable AS SELECT ca.catalog_artifact_id,av.version_id,'product_download_01' AS product_id FROM catalog_artifacts ca JOIN artifact_versions av ON av.catalog_artifact_id=ca.catalog_artifact_id WHERE ca.lifecycle_state='ACTIVE' AND av.version_state='ACTIVE'",
      "CREATE VIEW v_catalog_downloadable AS SELECT ca.catalog_artifact_id,av.version_id,'product_download_01' AS product_id FROM catalog_artifacts ca JOIN artifact_versions av ON av.catalog_artifact_id=ca.catalog_artifact_id JOIN blob_objects b ON b.blob_id=av.blob_id WHERE ca.lifecycle_state='ACTIVE' AND av.version_state='ACTIVE' AND b.object_state='AVAILABLE' AND b.verified_sha256=av.sha256 AND b.verified_size_bytes=av.size_bytes",
      "CREATE TABLE customer_download_reservations(download_id TEXT PRIMARY KEY,reservation_id TEXT NOT NULL UNIQUE,license_ref TEXT NOT NULL,device_hash TEXT NOT NULL,version_id TEXT NOT NULL,idempotency_key TEXT NOT NULL,expected_sha256 TEXT NOT NULL,expected_size_bytes INTEGER NOT NULL,filename TEXT NOT NULL,state TEXT NOT NULL,expires_at TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,committed_sha256 TEXT,committed_size_bytes INTEGER,UNIQUE(license_ref,idempotency_key))",
    ]);

    await db.prepare("INSERT INTO catalog_artifacts VALUES(?,?,?)")
      .bind("artifact_http_e2e_01", "integration-sample.edz", "ACTIVE").run();
    await db.prepare("INSERT INTO blob_objects VALUES(?,?,?,?,?,?,?)")
      .bind("blob_http_e2e_01", sha, sizeBytes, objectKey, "AVAILABLE", sha, sizeBytes).run();
    await db.prepare("INSERT INTO artifact_versions VALUES(?,?,?,?,?,?)")
      .bind(versionId, "artifact_http_e2e_01", "blob_http_e2e_01", sha, sizeBytes, "ACTIVE").run();

    workerEnv = {
      APP_ENV: "local",
      CUSTOMER_DOWNLOADS_LOCAL_ENABLED: "true",
      CUSTOMER_SESSION_LOCAL_ENABLED: "true",
      ALLOWED_ORIGIN: "https://tool.test",
      DB: db,
      SESSION_SIGNING_KEYS_JSON: JSON.stringify({ k1: "s".repeat(32) }),
      SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON: JSON.stringify([clientVersion]),
      LICENSE_SERVER_BASE_URL: "http://127.0.0.1:" + backend.bootstrap.port,
      LICENSE_SERVER_HMAC_SECRET: "h".repeat(32),
      R2_ACCOUNT_ID: accountId,
      R2_BUCKET_NAME: bucketName,
      R2_ACCESS_KEY_ID: "integration-test-access-key",
      R2_SECRET_ACCESS_KEY: "integration-test-secret-key-not-real",
    };
  });

  afterAll(async () => {
    await mf?.dispose();
    await backend?.stop();
  });

  function headers(idempotencyKey: string) {
    return {
      Authorization: "Bearer " + customerSessionToken,
      "X-OUMIJIA-Catalog-Client-Version": clientVersion,
      "Idempotency-Key": idempotencyKey,
      "Content-Type": "application/json",
    };
  }
  function getHeaders() {
    return {
      Authorization: "Bearer " + customerSessionToken,
      "X-OUMIJIA-Catalog-Client-Version": clientVersion,
    };
  }

  it("consumes the exact Backend-owned activation and reservation fixtures", () => {
    expect(process.env.OUMIJIA_BACKEND_REF_SHA).toBe("08002f01cfdfb793df394dfc8f1dccfeecdf2692");
    expect(committedReleaseContractEnabled).toBe(true);

    const backendRoot = process.env.OUMIJIA_BACKEND_REF_ROOT!;
    const lifecycle = JSON.parse(readFileSync(
      resolve(backendRoot, "contracts/m3/reservation_lifecycle_v1.json"), "utf8",
    ));
    const activation = JSON.parse(readFileSync(
      resolve(backendRoot, "contracts/m3/activation_session_v1.json"), "utf8",
    ));

    expect(lifecycle.fixture_version).toBe(1);
    expect(lifecycle.public_test_vectors_only).toBe(true);
    expect(lifecycle.status).toContain("CANDIDATE");
    expect(lifecycle.error_code_status).toMatchObject({
      LIMIT_REACHED: 429,
      COMMIT_CONFLICT: 409,
      RESERVATION_NOT_ACTIVE: 409,
      RESERVATION_EXPIRED: 410,
    });
    expect(lifecycle.vectors.map((vector: { id: string }) => vector.id)).toEqual(
      expect.arrayContaining([
        "quota_exhausted",
        "commit_replay_exact",
        "commit_conflict",
        "commit_after_released",
        "commit_after_expired",
        "release_after_committed",
        "release_replay",
        "release_after_expired",
        "race_commit_wins",
        "race_release_wins",
        "url_deferred",
      ]),
    );

    expect(activation.fixture_version).toBe(1);
    expect(activation.public_test_vectors_only).toBe(true);
    expect(activation.status).toContain("CANDIDATE");
    expect(activation.token.audience).toBe("edz-catalog");
    expect(activation.token.max_ttl_seconds).toBe(3600);
    expect(activation.token.required_claims).toEqual([
      "sub", "dev", "aud", "iat", "exp", "jti", "plan", "kid",
    ]);
    expect(activation.success_response.fields).toEqual([
      "license_ref", "session_token", "expires_at", "plan",
    ]);
  });

  it("runs License Key activation → reserve → commit/release over real HTTP", async () => {
    const productionActivationDenied = await worker.fetch(new Request("https://edge.test/api/v1/session/activate", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OUMIJIA-Catalog-Client-Version": clientVersion },
      body: JSON.stringify({
        license_key: backend.bootstrap.license_key,
        device_id: backend.bootstrap.device_id,
        client_version: clientVersion,
      }),
    }), { ...workerEnv, APP_ENV: "production", CUSTOMER_SESSION_LOCAL_ENABLED: "true" } as never);
    expect(productionActivationDenied.status).toBe(503);
    expect((await productionActivationDenied.json() as { error: { code: string } }).error.code)
      .toBe("CANDIDATE_ROUTE_DISABLED");

    const activationMissingVersionPolicy = await worker.fetch(new Request("https://edge.test/api/v1/session/activate", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OUMIJIA-Catalog-Client-Version": clientVersion },
      body: JSON.stringify({
        license_key: backend.bootstrap.license_key,
        device_id: backend.bootstrap.device_id,
        client_version: clientVersion,
      }),
    }), { ...workerEnv, SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON: undefined } as never);
    expect(activationMissingVersionPolicy.status).toBe(503);
    expect((await activationMissingVersionPolicy.json() as { error: { code: string } }).error.code)
      .toBe("CLIENT_VERSION_POLICY_NOT_CONFIGURED");

    const missingVersionHeader = await worker.fetch(new Request("https://edge.test/api/v1/session/activate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        license_key: backend.bootstrap.license_key,
        device_id: backend.bootstrap.device_id,
        client_version: clientVersion,
      }),
    }), workerEnv as never);
    expect(missingVersionHeader.status).toBe(400);
    expect((await missingVersionHeader.json() as { error: { code: string } }).error.code)
      .toBe("CLIENT_VERSION_REQUIRED");

    const activation = await worker.fetch(new Request("https://edge.test/api/v1/session/activate", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OUMIJIA-Catalog-Client-Version": clientVersion },
      body: JSON.stringify({
        license_key: backend.bootstrap.license_key,
        device_id: backend.bootstrap.device_id,
        client_version: clientVersion,
      }),
    }), workerEnv as never);
    expect(activation.status).toBe(200);
    const activationBody = await activation.json() as {
      data: { license_ref: string; session_token: string; expires_at: string; plan: string };
      error: unknown;
    };
    expect(activationBody.error).toBeNull();
    expect(activationBody.data.license_ref).toBe(backend.bootstrap.license_ref);
    expect(activationBody.data.session_token.length).toBeGreaterThan(20);
    expect(Date.parse(activationBody.data.expires_at)).toBeGreaterThan(Date.now());
    expect(activationBody.data.plan).toBe("FREE");
    expect((activationBody.data as unknown as Record<string, unknown>).quota_limit).toBeUndefined();
    customerSessionToken = activationBody.data.session_token;

    const oversizedActivation = await worker.fetch(new Request("https://edge.test/api/v1/session/activate", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Content-Length": "4097",
        "X-OUMIJIA-Catalog-Client-Version": clientVersion,
      },
      body: JSON.stringify({
        license_key: backend.bootstrap.license_key,
        device_id: backend.bootstrap.device_id,
        client_version: clientVersion,
      }),
    }), workerEnv as never);
    expect(oversizedActivation.status).toBe(413);
    expect((await oversizedActivation.json() as { error: { code: string } }).error.code).toBe("INVALID_REQUEST");

    const invalidLicense = await worker.fetch(new Request("https://edge.test/api/v1/session/activate", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OUMIJIA-Catalog-Client-Version": clientVersion },
      body: JSON.stringify({
        license_key: "OUMIJ-INVALID-KEY-0000",
        device_id: backend.bootstrap.device_id,
        client_version: clientVersion,
      }),
    }), workerEnv as never);
    expect(invalidLicense.status).toBe(403);
    expect((await invalidLicense.json() as { error: { code: string } }).error.code).toBe("LICENSE_REQUIRED");

    const mismatchedDevice = await worker.fetch(new Request("https://edge.test/api/v1/session/activate", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OUMIJIA-Catalog-Client-Version": clientVersion },
      body: JSON.stringify({
        license_key: backend.bootstrap.license_key,
        device_id: backend.bootstrap.device_id + "-other",
        client_version: clientVersion,
      }),
    }), workerEnv as never);
    expect(mismatchedDevice.status).toBe(403);
    expect((await mismatchedDevice.json() as { error: { code: string } }).error.code).toBe("FORBIDDEN");

    const unsupportedClient = await worker.fetch(new Request("https://edge.test/api/v1/session/activate", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OUMIJIA-Catalog-Client-Version": "1.2.3.5" },
      body: JSON.stringify({
        license_key: backend.bootstrap.license_key,
        device_id: backend.bootstrap.device_id,
        client_version: "1.2.3.5",
      }),
    }), workerEnv as never);
    expect(unsupportedClient.status).toBe(400);
    expect((await unsupportedClient.json() as { error: { code: string } }).error.code).toBe("CLIENT_VERSION_UNSUPPORTED");

    const productionDenied = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
      method: "POST",
      headers: headers("http-e2e-production-deny"),
      body: JSON.stringify({ version_id: versionId }),
    }), { ...workerEnv, APP_ENV: "production", CUSTOMER_DOWNLOADS_LOCAL_ENABLED: "true" } as never);
    expect(productionDenied.status).toBe(503);
    expect((await productionDenied.json() as { error: { code: string } }).error.code).toBe("CANDIDATE_ROUTE_DISABLED");

    const missingVersionPolicy = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
      method: "POST",
      headers: headers("http-e2e-no-version-policy"),
      body: JSON.stringify({ version_id: versionId }),
    }), { ...workerEnv, SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON: undefined } as never);
    expect(missingVersionPolicy.status).toBe(503);
    expect((await missingVersionPolicy.json() as { error: { code: string } }).error.code)
      .toBe("CLIENT_VERSION_POLICY_NOT_CONFIGURED");

    const preflight = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
      method: "OPTIONS",
      headers: { Origin: "https://tool.test", "Access-Control-Request-Method": "DELETE" },
    }), workerEnv as never);
    expect(preflight.status).toBe(204);
    expect(preflight.headers.get("access-control-allow-methods")).toContain("DELETE");

    const created = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
      method: "POST",
      headers: headers("http-e2e-reserve-0001"),
      body: JSON.stringify({ version_id: versionId }),
    }), workerEnv as never);
    expect(created.status).toBe(201);
    const createdPayload = await created.json() as { data: Record<string, unknown>; error: unknown };
    expect(createdPayload.error).toBeNull();
    const firstId = String(createdPayload.data.download_id);
    expect(firstId).toMatch(/^res_[A-Za-z0-9_-]{8,128}$/);
    expect(createdPayload.data.state).toBe("DOWNLOADING");
    const signedUrl = new URL(String(createdPayload.data.url));
    expect(signedUrl.protocol).toBe("https:");
    expect(signedUrl.hostname).toBe(accountId + ".r2.cloudflarestorage.com");
    expect(createdPayload.data.expected_sha256).toBe(sha);
    expect(createdPayload.data.expected_size_bytes).toBe(sizeBytes);

    const replay = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
      method: "POST",
      headers: headers("http-e2e-reserve-0001"),
      body: JSON.stringify({ version_id: versionId }),
    }), workerEnv as never);
    expect(replay.status).toBe(200);
    expect((await replay.json() as { data: { download_id: string } }).data.download_id).toBe(firstId);

    const refresh = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + firstId, {
      method: "GET", headers: getHeaders(),
    }), workerEnv as never);
    expect(refresh.status).toBe(200);
    expect((await refresh.json() as { data: { download_id: string } }).data.download_id).toBe(firstId);

    const commitBody = JSON.stringify({ sha256: sha, size_bytes: sizeBytes });
    const commit = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + firstId + "/commit", {
      method: "POST", headers: getHeaders(), body: commitBody,
    }), workerEnv as never);
    expect(commit.status).toBe(200);
    expect((await commit.json() as { data: { state: string } }).data.state).toBe("COMMITTED");

    const commitReplay = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + firstId + "/commit", {
      method: "POST", headers: getHeaders(), body: commitBody,
    }), workerEnv as never);
    expect(commitReplay.status).toBe(200);
    expect((await commitReplay.json() as { data: { state: string } }).data.state).toBe("COMMITTED");

    const releaseCommitted = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + firstId, {
      method: "DELETE", headers: getHeaders(),
    }), workerEnv as never);
    if (committedReleaseContractEnabled) {
      expect(releaseCommitted.status).toBe(200);
      expect((await releaseCommitted.json() as { data: { download_id: string; state: string } }).data)
        .toMatchObject({ download_id: firstId, state: "COMMITTED" });

      const releaseCommittedReplay = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + firstId, {
        method: "DELETE", headers: getHeaders(),
      }), workerEnv as never);
      expect(releaseCommittedReplay.status).toBe(200);
      expect((await releaseCommittedReplay.json() as { data: { download_id: string; state: string } }).data)
        .toMatchObject({ download_id: firstId, state: "COMMITTED" });
    } else {
      // e40f80d is intentionally pinned until AGENT-02 publishes its contract
      // commit. The Worker must reject this legacy response rather than invent
      // a success DTO or misreport the reservation as RELEASED.
      expect(releaseCommitted.status).toBe(502);
      expect((await releaseCommitted.json() as { error: { code: string } }).error.code)
        .toBe("LICENSE_SERVER_CONTRACT_MISMATCH");
    }

    const committedMirrorAfterRelease = await db.prepare(
      "SELECT state,committed_sha256,committed_size_bytes FROM customer_download_reservations WHERE download_id=?",
    ).bind(firstId).first<{ state: string; committed_sha256: string | null; committed_size_bytes: number | null }>();
    expect(committedMirrorAfterRelease).toEqual({ state: "COMMITTED", committed_sha256: sha, committed_size_bytes: sizeBytes });

    const second = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
      method: "POST",
      headers: headers("http-e2e-reserve-0002"),
      body: JSON.stringify({ version_id: versionId }),
    }), workerEnv as never);
    expect(second.status).toBe(201);
    const secondId = String((await second.json() as { data: { download_id: string } }).data.download_id);

    const release = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + secondId, {
      method: "DELETE", headers: getHeaders(),
    }), workerEnv as never);
    expect(release.status).toBe(200);
    expect((await release.json() as { data: { state: string } }).data.state).toBe("RELEASED");

    const releaseReplay = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + secondId, {
      method: "DELETE", headers: getHeaders(),
    }), workerEnv as never);
    expect(releaseReplay.status).toBe(200);
    expect((await releaseReplay.json() as { data: { state: string } }).data.state).toBe("RELEASED");

    const commitReleased = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + secondId + "/commit", {
      method: "POST", headers: getHeaders(), body: commitBody,
    }), workerEnv as never);
    expect(commitReleased.status).toBe(409);
    expect((await commitReleased.json() as { error: { code: string } }).error.code).toBe("RESERVATION_NOT_ACTIVE");

    const third = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
      method: "POST",
      headers: headers("http-e2e-reserve-0003"),
      body: JSON.stringify({ version_id: versionId }),
    }), workerEnv as never);
    expect(third.status).toBe(201);
    const thirdId = String((await third.json() as { data: { download_id: string } }).data.download_id);

    // Race the real Worker HTTP gateway against the real Python License Server.
    // The Backend SQLite transaction is the terminal-state authority.
    const [raceCommit, raceRelease] = await Promise.all([
      worker.fetch(new Request("https://edge.test/api/v1/downloads/" + thirdId + "/commit", {
        method: "POST", headers: getHeaders(), body: commitBody,
      }), workerEnv as never),
      worker.fetch(new Request("https://edge.test/api/v1/downloads/" + thirdId, {
        method: "DELETE", headers: getHeaders(),
      }), workerEnv as never),
    ]);
    const raceCommitPayload = await raceCommit.json() as { data?: { state: string }; error?: { code: string } };
    const raceReleasePayload = await raceRelease.json() as { data?: { state: string }; error?: { code: string } };
    const commitWon = raceCommit.status === 200 && raceCommitPayload.data?.state === "COMMITTED";
    const releaseWon = raceRelease.status === 200 && raceReleasePayload.data?.state === "RELEASED";
    // If commit wins, a concurrent/subsequent release is a successful COMMITTED
    // no-op too. If release wins, commit is rejected and release remains RELEASED.
    expect(Number(commitWon) + Number(releaseWon)).toBe(1);
    if (commitWon) {
      if (committedReleaseContractEnabled) {
        expect(raceRelease.status).toBe(200);
        expect(raceReleasePayload.data?.state).toBe("COMMITTED");
      } else {
        expect(raceRelease.status).toBe(502);
        expect(raceReleasePayload.error?.code).toBe("LICENSE_SERVER_CONTRACT_MISMATCH");
      }
    } else {
      expect(raceCommit.status).toBe(409);
      expect(raceCommitPayload.error?.code).toBe("RESERVATION_NOT_ACTIVE");
      expect(raceRelease.status).toBe(200);
      expect(raceReleasePayload.data?.state).toBe("RELEASED");
    }

    const terminal = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + thirdId, {
      method: "GET", headers: getHeaders(),
    }), workerEnv as never);
    const terminalPayload = await terminal.json() as { data?: { state: string }; error?: { code: string } };
    if (commitWon) {
      expect(terminal.status).toBe(200);
      expect(terminalPayload.data?.state).toBe("COMMITTED");
    } else {
      expect(terminal.status).toBe(409);
      expect(terminalPayload.error?.code).toBe("RESERVATION_NOT_ACTIVE");
    }

    const thirdMirror = await db.prepare(
      "SELECT state,committed_sha256,committed_size_bytes FROM customer_download_reservations WHERE download_id=?",
    ).bind(thirdId).first<{ state: string; committed_sha256: string | null; committed_size_bytes: number | null }>();
    if (commitWon) {
      expect(thirdMirror).toEqual({ state: "COMMITTED", committed_sha256: sha, committed_size_bytes: sizeBytes });
    } else {
      expect(thirdMirror?.state).toBe("RELEASED");
    }

    // If RELEASED won, it consumed no quota; commit a separate authorization.
    if (releaseWon) {
      const fourth = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
        method: "POST",
        headers: headers("http-e2e-reserve-0004"),
        body: JSON.stringify({ version_id: versionId }),
      }), workerEnv as never);
      expect(fourth.status).toBe(201);
      const fourthId = String((await fourth.json() as { data: { download_id: string } }).data.download_id);
      const fourthCommit = await worker.fetch(new Request("https://edge.test/api/v1/downloads/" + fourthId + "/commit", {
        method: "POST", headers: getHeaders(), body: commitBody,
      }), workerEnv as never);
      expect(fourthCommit.status).toBe(200);
    }

    const overQuota = await worker.fetch(new Request("https://edge.test/api/v1/downloads", {
      method: "POST",
      headers: headers("http-e2e-reserve-0005"),
      body: JSON.stringify({ version_id: versionId }),
    }), workerEnv as never);
    expect(overQuota.status).toBe(429);
    const overQuotaPayload = await overQuota.json() as {
      error: { code: string; retryable: boolean; details: Record<string, unknown> | null };
    };
    expect(overQuotaPayload.error.code).toBe("LIMIT_REACHED");
    expect(overQuotaPayload.error.retryable).toBe(true);
    expect(overQuotaPayload.error.details).not.toBeNull();
    expect(Object.keys(overQuotaPayload.error.details!).sort()).toEqual([
      "committed", "limit", "live", "period_end", "retry_after",
    ]);
    expect(overQuotaPayload.error.details).toMatchObject({ committed: 2, live: 0, limit: 2 });
    expect(overQuotaPayload.error.details!.retry_after).toEqual(expect.any(Number));
    expect((overQuotaPayload.error.details!.retry_after as number)).toBeGreaterThan(0);
    expect(Date.parse(String(overQuotaPayload.error.details!.period_end))).toBeGreaterThan(Date.now());

    const mirror = await db.prepare(
      "SELECT state,committed_sha256,committed_size_bytes FROM customer_download_reservations WHERE download_id=?",
    ).bind(firstId).first<{ state: string; committed_sha256: string | null; committed_size_bytes: number | null }>();
    expect(mirror).toEqual({ state: "COMMITTED", committed_sha256: sha, committed_size_bytes: sizeBytes });
  });
});
