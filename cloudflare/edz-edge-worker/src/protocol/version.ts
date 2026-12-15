/**
 * Canonical cross-platform client version policy (M1).
 * Exactly MAJOR.MINOR.PATCH.BUILD; ASCII decimal; no leading zeroes except "0".
 */

export type VersionTuple = readonly [number, number, number, number];

const MAX_COMPONENT = 2_147_483_647;
const CANONICAL_VERSION =
  /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$/;

export class InvalidClientVersionError extends Error {
  constructor() {
    super("Client version must be canonical MAJOR.MINOR.PATCH.BUILD.");
    this.name = "InvalidClientVersionError";
  }
}

export function parseCanonicalClientVersion(value: unknown): VersionTuple {
  if (typeof value !== "string") {
    throw new InvalidClientVersionError();
  }

  const match = CANONICAL_VERSION.exec(value);
  if (!match) {
    throw new InvalidClientVersionError();
  }

  const parts = match.slice(1).map((part) => Number(part));
  if (
    parts.length !== 4 ||
    parts.some(
      (part) =>
        !Number.isSafeInteger(part) ||
        part < 0 ||
        part > MAX_COMPONENT,
    )
  ) {
    throw new InvalidClientVersionError();
  }

  return parts as unknown as VersionTuple;
}

export function compareCanonicalClientVersions(
  left: string,
  right: string,
): -1 | 0 | 1 {
  const a = parseCanonicalClientVersion(left);
  const b = parseCanonicalClientVersion(right);

  for (let index = 0; index < 4; index += 1) {
    if (a[index] < b[index]) return -1;
    if (a[index] > b[index]) return 1;
  }
  return 0;
}
