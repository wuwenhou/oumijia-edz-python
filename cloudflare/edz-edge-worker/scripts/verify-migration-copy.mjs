import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const projectDir = dirname(fileURLToPath(import.meta.url));
const canonicalPath = resolve(projectDir, "../../../migrations/d1/0001_catalog_m1.sql");
const workerCopyPath = resolve(projectDir, "../migrations/0001_catalog_m1.sql");

const canonical = readFileSync(canonicalPath);
const workerCopy = readFileSync(workerCopyPath);

if (!canonical.equals(workerCopy)) {
  console.error("Worker migration copy differs from the accepted M2 D1-safe migration.");
  process.exitCode = 1;
} else {
  console.log("Worker migration copy matches migrations/d1/0001_catalog_m1.sql.");
}
