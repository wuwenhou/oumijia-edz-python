export const FILENAME_KEY_V1_PREFIX = "@edz-file:";

export class FilenameKeyV1Error extends Error {
  readonly code = "INVALID_FILENAME_KEY_V1";
  constructor(message: string) {
    super(message);
    this.name = "FilenameKeyV1Error";
  }
}

function basenameOf(input: string): string {
  if (typeof input !== "string" || input.length === 0) {
    throw new FilenameKeyV1Error("Filename input must not be empty.");
  }
  const separator = Math.max(input.lastIndexOf("/"), input.lastIndexOf("\\"));
  const basename = input.slice(separator + 1);
  if (!basename) throw new FilenameKeyV1Error("Filename input must end with a basename.");
  return basename;
}

function normalizeBasename(value: string): string {
  return value.normalize("NFC").toLowerCase();
}

/** Canonical cross-system wire key proposed by Windows M3. */
export function filenameKeyV1FromPath(input: string): string {
  return FILENAME_KEY_V1_PREFIX + normalizeBasename(basenameOf(input));
}

/** Historical D1 index representation: NFC(basename).lower(), without sentinel. */
export function filenameKeyV1StoredFromPath(input: string): string {
  return normalizeBasename(basenameOf(input));
}

/** Convert a canonical API/wire key to the unchanged historical D1 index value. */
export function filenameKeyV1WireToD1Index(wireKey: string): string {
  if (typeof wireKey !== "string" || !wireKey.startsWith(FILENAME_KEY_V1_PREFIX)) {
    throw new FilenameKeyV1Error("Wire filename_key_v1 must start with @edz-file:.");
  }
  const stored = wireKey.slice(FILENAME_KEY_V1_PREFIX.length);
  if (!stored || stored !== normalizeBasename(stored) || /[\\/]/.test(stored)) {
    throw new FilenameKeyV1Error("Wire filename_key_v1 is not canonical.");
  }
  return stored;
}

/** Project an unchanged historical D1 index value into the proposed wire form. */
export function filenameKeyV1D1IndexToWire(storedValue: string): string {
  if (
    typeof storedValue !== "string" ||
    !storedValue ||
    storedValue !== normalizeBasename(storedValue) ||
    /[\\/]/.test(storedValue)
  ) {
    throw new FilenameKeyV1Error("Stored filename_key_v1 index value is not canonical.");
  }
  return FILENAME_KEY_V1_PREFIX + storedValue;
}

/**
 * Convert a user-entered bare filename prefix or canonical wire prefix into
 * the historical prefixless D1 index range. This helper is deliberately not
 * wired into repository SQL until Backend approves the storage/wire mapping.
 */
export function filenameKeyV1SearchPrefixToD1Index(input: string): string {
  if (typeof input !== "string") throw new FilenameKeyV1Error("Filename prefix must be a string.");
  const withoutSentinel = input.startsWith(FILENAME_KEY_V1_PREFIX)
    ? input.slice(FILENAME_KEY_V1_PREFIX.length)
    : input;
  if (!withoutSentinel || /[\\/]/.test(withoutSentinel)) {
    throw new FilenameKeyV1Error("Filename prefix must contain a basename prefix, not a path.");
  }
  return withoutSentinel.normalize("NFC").toLowerCase();
}
