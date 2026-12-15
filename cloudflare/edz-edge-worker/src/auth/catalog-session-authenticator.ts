import {
  SessionTokenError,
  verifySessionToken,
  type SessionKeyResolver,
} from "./session";
import { compareCanonicalClientVersions, InvalidClientVersionError } from "../protocol/version";
import { SnapshotResolverError, type SnapshotResolverAuthContext } from "../snapshot/resolver";

export type LocalCatalogSessionAuthenticatorOptions = {
  /** Resolve a trusted License Server session-signing key by its signed kid claim. */
  resolveKey: SessionKeyResolver;
  /** Test seam; production uses the current UTC Unix timestamp. */
  nowSeconds?: () => number;
};

/**
 * Builds the read-only catalogue authenticator described by the Backend
 * License Server protocol. It verifies the signed oumj1 token locally:
 * HMAC-SHA-256, aud=edz-catalog, required claims and exp/iat with max TTL 1h.
 *
 * IMPORTANT: this does not query the sessions table or prove immediate
 * revocation/current licence state. The protocol permits read-only catalogue
 * access with an unexpired signed token until expiry; revocation is authoritative
 * at the next server-authoritative operation (activation/reserve/commit/release).
 * Those operations must never rely on this local verifier alone.
 */
export function createLocalCatalogSessionAuthenticator(
  options: LocalCatalogSessionAuthenticatorOptions,
): (
  bearerToken: string,
  clientVersion: string,
) => Promise<SnapshotResolverAuthContext> {
  if (!options || typeof options.resolveKey !== "function") {
    throw new Error("A trusted session signing-key resolver is required.");
  }

  return async (bearerToken, clientVersion) => {
    try {
      // Validate the client version before touching the key resolver.
      compareCanonicalClientVersions(clientVersion, clientVersion);
    } catch (error) {
      if (error instanceof InvalidClientVersionError) {
        throw new SnapshotResolverError(
          "CLIENT_VERSION_INVALID",
          400,
          "Client version must be canonical MAJOR.MINOR.PATCH.BUILD.",
        );
      }
      throw error;
    }

    try {
      await verifySessionToken(bearerToken, {
        resolveKey: options.resolveKey,
        nowSeconds: options.nowSeconds?.(),
        audience: "edz-catalog",
      });
      return {
        authenticated: true,
        client_version: clientVersion,
      };
    } catch (error) {
      if (error instanceof SessionTokenError) {
        throw new SnapshotResolverError(
          error.code,
          401,
          error.message,
          false,
        );
      }
      // Key-store outage, malformed key material or crypto setup failures
      // must fail closed without exposing key/configuration details.
      throw new SnapshotResolverError(
        "SESSION_AUTH_UNAVAILABLE",
        503,
        "The catalogue session verifier is unavailable.",
        true,
      );
    }
  };
}
