const SHA256_HEX = /^[0-9a-f]{64}$/;

export class InvalidObjectKeyError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "InvalidObjectKeyError";
  }
}

export function normalizeSha256(value: string): string {
  if (!SHA256_HEX.test(value)) {
    throw new InvalidObjectKeyError("SHA-256 must be 64 lowercase hexadecimal characters.");
  }
  return value;
}

export function blobObjectKey(sha256: string): string {
  const hash = normalizeSha256(sha256);
  return `edz/sha256/${hash.slice(0, 2)}/${hash}.edz`;
}

export function assertCanonicalBlobObjectKey(key: string, sha256: string): void {
  if (key !== blobObjectKey(sha256)) {
    throw new InvalidObjectKeyError("The R2 object key does not match the canonical SHA-256 key.");
  }
}

export function snapshotShardObjectKey(
  snapshotId: string,
  shardNumber: number,
  compression: "zstd" | "zip" | "none" = "zstd",
): string {
  if (!/^[A-Za-z0-9_-]{8,80}$/.test(snapshotId)) {
    throw new InvalidObjectKeyError("Invalid snapshot identifier.");
  }
  if (!Number.isInteger(shardNumber) || shardNumber < 0 || shardNumber > 99999) {
    throw new InvalidObjectKeyError("Invalid snapshot shard number.");
  }
  const extension = compression === "zstd" ? ".sqlite.zst" : compression === "zip" ? ".sqlite.zip" : ".sqlite";
  return `catalog-snapshots/v3/${snapshotId}/shard-${String(shardNumber).padStart(5, "0")}${extension}`;
}

export function snapshotManifestObjectKey(snapshotId: string): string {
  if (!/^[A-Za-z0-9_-]{8,80}$/.test(snapshotId)) {
    throw new InvalidObjectKeyError("Invalid snapshot identifier.");
  }
  return `catalog-snapshots/v3/${snapshotId}/manifest.json`;
}

export function deltaPartObjectKey(baseSnapshotId: string, batchId: string, partNumber: number): string {
  if (!/^[A-Za-z0-9_-]{8,80}$/.test(baseSnapshotId) || !/^[A-Za-z0-9_-]{8,80}$/.test(batchId)) {
    throw new InvalidObjectKeyError("Invalid snapshot or delta identifier.");
  }
  if (!Number.isInteger(partNumber) || partNumber < 0 || partNumber > 99999) {
    throw new InvalidObjectKeyError("Invalid delta part number.");
  }
  return `catalog-deltas/v3/${baseSnapshotId}/${batchId}/events-${String(partNumber).padStart(5, "0")}.jsonl.zst`;
}

export function deltaManifestObjectKey(baseSnapshotId: string, batchId: string): string {
  if (!/^[A-Za-z0-9_-]{8,80}$/.test(baseSnapshotId) || !/^[A-Za-z0-9_-]{8,80}$/.test(batchId)) {
    throw new InvalidObjectKeyError("Invalid snapshot or delta identifier.");
  }
  return `catalog-deltas/v3/${baseSnapshotId}/${batchId}/manifest.json`;
}
