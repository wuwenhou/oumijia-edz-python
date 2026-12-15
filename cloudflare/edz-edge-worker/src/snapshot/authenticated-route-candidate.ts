import {
  createLocalCatalogSessionAuthenticator,
  type LocalCatalogSessionAuthenticatorOptions,
} from "../auth/catalog-session-authenticator";
import {
  createSnapshotRouteCandidate,
  type SnapshotRouteCandidateDependencies,
} from "./route-candidate";

/**
 * Compose the isolated HTTP snapshot route candidate with the local
 * oumj1/License-Server-signature verifier. The key resolver is injected;
 * this function does not read or configure Worker secrets.
 *
 * This is for read-only catalogue access only. License Server revocation is
 * authoritative on the next server-side operation, not polled on every read.
 */
export type AuthenticatedSnapshotRouteCandidateDependencies =
  Omit<SnapshotRouteCandidateDependencies, "authenticate"> &
  LocalCatalogSessionAuthenticatorOptions;

export function createAuthenticatedSnapshotRouteCandidate(
  dependencies: AuthenticatedSnapshotRouteCandidateDependencies,
): (request: Request) => Promise<Response | null> {
  const {
    resolveKey,
    nowSeconds,
    registry,
    signer,
    allowedStorageHosts,
    now,
    requestId,
  } = dependencies;
  const authenticate = createLocalCatalogSessionAuthenticator({
    resolveKey,
    nowSeconds,
  });
  return createSnapshotRouteCandidate({
    authenticate,
    registry,
    signer,
    allowedStorageHosts,
    now,
    requestId,
  });
}
