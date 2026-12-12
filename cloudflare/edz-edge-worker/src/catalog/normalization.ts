export class CatalogInputError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "CatalogInputError";
    this.code = code;
  }
}

// D1 M1 migration and the M2 backend generator persist NFC + lower() without
// the "@edz-file:" sentinel. The Windows local DB contract currently includes
// that sentinel; this cross-workstream discrepancy is recorded for review.
export function normalizeFilenamePrefix(input: string): string {
  const trimmed = input.trim();
  if (!trimmed || trimmed.length > 240) {
    throw new CatalogInputError("INVALID_FILENAME_PREFIX", "filename_prefix must contain 1..240 characters.");
  }
  if (trimmed.includes("/") || trimmed.includes("\\")) {
    throw new CatalogInputError("INVALID_FILENAME_PREFIX", "filename_prefix must not be a path.");
  }
  return trimmed.normalize("NFC").toLowerCase();
}

// Smallest Unicode scalar string strictly above every string with this prefix,
// under SQLite BINARY ordering. UTF-8 preserves scalar-value order.
export function lexicographicPrefixSuccessor(prefix: string): string {
  const points = Array.from(prefix, (character) => character.codePointAt(0)!);
  for (let index = points.length - 1; index >= 0; index -= 1) {
    const current = points[index];
    if (current < 0x10ffff) {
      let next = current + 1;
      if (next >= 0xd800 && next <= 0xdfff) next = 0xe000;
      return String.fromCodePoint(...points.slice(0, index), next);
    }
  }
  throw new CatalogInputError("INVALID_FILENAME_PREFIX", "filename_prefix has no finite upper bound.");
}

export function normalizeManufacturerFilter(input: string): string {
  const normalized = input.normalize("NFC").trim().toLowerCase();
  if (!normalized || normalized.length > 200) {
    throw new CatalogInputError("INVALID_MANUFACTURER", "manufacturer must contain 1..200 characters.");
  }
  return normalized;
}

export function validatePartKey(input: string): string {
  const partKey = input.trim();
  if (!partKey || partKey.length > 256) {
    throw new CatalogInputError("INVALID_PART_KEY", "part_key must contain 1..256 characters.");
  }
  return partKey;
}
