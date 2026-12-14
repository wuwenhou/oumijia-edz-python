import contract from "../../../../contracts/filename_key_v1_unicode_15_1.json";

export const FILENAME_KEY_V1_PREFIX = "@edz-file:";

export class FilenameKeyV1Error extends Error {
  readonly code = "INVALID_FILENAME_KEY_V1";
  constructor(message: string) {
    super(message);
    this.name = "FilenameKeyV1Error";
  }
}

type LowerRange = { start: number; end: number; offset: number };

const LOWER_RANGES: LowerRange[] = contract.lowercase_ranges.split(",").map((entry) => {
  const [span, deltaText] = entry.split(":");
  const [startText, endText] = span.split("-");
  const offsetSign = deltaText.startsWith("-") ? -1 : 1;
  const offset = offsetSign * Number.parseInt(deltaText.slice(1), 16);
  return {
    start: Number.parseInt(startText, 16),
    end: Number.parseInt(endText, 16),
    offset,
  };
});

function basenameOf(input: string): string {
  if (typeof input !== "string" || input.length === 0) {
    throw new FilenameKeyV1Error("Filename input must not be empty.");
  }
  const separator = Math.max(input.lastIndexOf("/"), input.lastIndexOf("\\"));
  const basename = input.slice(separator + 1);
  if (!basename) throw new FilenameKeyV1Error("Filename input must end with a basename.");
  return basename;
}

/** Apply the frozen Unicode 15.1 per-scalar, single-scalar lowercase table. */
function unicode151Lower(value: string): string {
  let output = "";
  for (const scalar of value) {
    const codePoint = scalar.codePointAt(0);
    if (codePoint === undefined || (scalar.length === 1 && codePoint >= 0xd800 && codePoint <= 0xdfff)) {
      throw new FilenameKeyV1Error("Filename contains an invalid Unicode scalar.");
    }

    let low = 0;
    let high = LOWER_RANGES.length - 1;
    let mapped = codePoint;
    while (low <= high) {
      const middle = (low + high) >>> 1;
      const range = LOWER_RANGES[middle];
      if (codePoint < range.start) high = middle - 1;
      else if (codePoint > range.end) low = middle + 1;
      else {
        mapped = codePoint + range.offset;
        break;
      }
    }
    output += String.fromCodePoint(mapped);
  }
  return output;
}

function normalizeBasename(value: string): string {
  return unicode151Lower(value.normalize("NFC"));
}

/** Canonical customer wire key candidate: @edz-file: + normalized basename. */
export function filenameKeyV1FromPath(input: string): string {
  return FILENAME_KEY_V1_PREFIX + normalizeBasename(basenameOf(input));
}

/** Prefixless physical-index candidate; computed by the same pinned algorithm. */
export function filenameKeyV1StoredFromPath(input: string): string {
  return normalizeBasename(basenameOf(input));
}

/** Convert a canonical API/wire key to the prefixless D1 index candidate. */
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

/** Project a validated prefixless index value into the proposed wire form. */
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

/** Normalize a bare or sentinel-bearing prefix for a binary D1 range query. */
export function filenameKeyV1SearchPrefixToD1Index(input: string): string {
  if (typeof input !== "string") throw new FilenameKeyV1Error("Filename prefix must be a string.");
  const withoutSentinel = input.startsWith(FILENAME_KEY_V1_PREFIX)
    ? input.slice(FILENAME_KEY_V1_PREFIX.length)
    : input;
  if (!withoutSentinel || /[\\/]/.test(withoutSentinel)) {
    throw new FilenameKeyV1Error("Filename prefix must contain a basename prefix, not a path.");
  }
  return normalizeBasename(withoutSentinel);
}
