import { decodeCatalogCursor, digestCatalogFilters, encodeCatalogCursor } from "./cursor";
import {
  lexicographicPrefixSuccessor,
  normalizeFilenamePrefix,
  normalizeManufacturerFilter,
  validatePartKey,
} from "./normalization";

export interface D1Result<T> {
  results: T[];
  success: boolean;
  meta?: { rows_read?: number; rows_written?: number; duration?: number };
}
export interface D1Statement {
  bind(...values: Array<string | number | null>): D1Statement;
  all<T>(): Promise<D1Result<T>>;
}
export interface CatalogD1Database {
  prepare(sql: string): D1Statement;
}

export type CatalogSearchInput = {
  partKey?: string;
  filenamePrefix?: string;
  manufacturer?: string;
  limit?: number;
  cursor?: string;
};
export type CatalogSearchRow = {
  catalog_artifact_id: string;
  publication_id: string;
  version_id: string;
  product_id: string;
  part_key: string;
  filename: string;
  filename_key_v1: string;
  sha256: string;
  size_bytes: number;
  validation_level: "SOURCE_ORIGINAL" | "STRUCTURAL_ONLY" | "EPLAN_APPROVED";
  validation_label: string;
  availability: "AVAILABLE" | "PENDING_CACHE" | "UNAVAILABLE";
  manufacturer: string | null;
  product_group: string | null;
  description: string | null;
  ean: string | null;
  published_at: string | null;
  schema_version: number;
};
export type CatalogSearchPage = { items: CatalogSearchRow[]; next_cursor: string | null; page_size: number };

export class CatalogRepositoryError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "CatalogRepositoryError";
    this.code = code;
  }
}

type Filters = {
  partKey: string | null;
  filenamePrefixKey: string | null;
  manufacturer: string | null;
};
const DEFAULT_LIMIT = 30;
const MAX_LIMIT = 100;
const CURSOR_TTL_MS = 30 * 60 * 1000;

function parseLimit(value: number | undefined): number {
  if (value === undefined) return DEFAULT_LIMIT;
  if (!Number.isInteger(value) || value < 1 || value > MAX_LIMIT) {
    throw new CatalogRepositoryError("INVALID_LIMIT", "limit must be an integer between 1 and 100.");
  }
  return value;
}

function normalizeFilters(input: CatalogSearchInput): Filters {
  const filters: Filters = {
    partKey: input.partKey === undefined ? null : validatePartKey(input.partKey),
    filenamePrefixKey: input.filenamePrefix === undefined ? null : normalizeFilenamePrefix(input.filenamePrefix),
    manufacturer: input.manufacturer === undefined ? null : normalizeManufacturerFilter(input.manufacturer),
  };
  if (!filters.partKey && !filters.filenamePrefixKey && !filters.manufacturer) {
    throw new CatalogRepositoryError(
      "FILTER_REQUIRED",
      "Provide part_key, filename_prefix, or manufacturer. Unbounded text search is not enabled.",
    );
  }
  return filters;
}

function buildSql(filters: Filters, hasCursor: boolean): string {
  const where = [
    "ca.lifecycle_state = 'ACTIVE'",
    "cp.publication_state = 'RECORDED'",
    "av.version_state = 'ACTIVE'",
  ];
  if (filters.partKey !== null) where.push("p.eplan_part_key = ?");
  if (filters.filenamePrefixKey !== null) where.push("ca.filename_key_v1 >= ?", "ca.filename_key_v1 < ?");
  if (filters.manufacturer !== null) where.push("m.normalized_name = ?");
  if (hasCursor) {
    where.push("(ca.filename_key_v1 > ? OR (ca.filename_key_v1 = ? AND ca.catalog_artifact_id > ?))");
  }

  return `
SELECT
  ca.catalog_artifact_id,
  cp.publication_id,
  av.version_id,
  p.product_id,
  p.eplan_part_key AS part_key,
  ca.filename_original AS filename,
  ca.filename_key_v1,
  av.sha256,
  av.size_bytes,
  vv.validation_level,
  COALESCE(
    lp.customer_label,
    CASE WHEN vv.validation_level = 'SOURCE_ORIGINAL'
      THEN 'Original source file — EPLAN import not independently verified.'
      ELSE NULL
    END
  ) AS validation_label,
  CASE
    WHEN b.object_state = 'AVAILABLE'
      AND b.verified_sha256 = av.sha256
      AND b.verified_size_bytes = av.size_bytes
      THEN 'AVAILABLE'
    WHEN EXISTS (
      SELECT 1 FROM source_locations sl
      WHERE sl.version_id = av.version_id AND sl.availability_state = 'AVAILABLE'
    ) THEN 'PENDING_CACHE'
    ELSE 'UNAVAILABLE'
  END AS availability,
  m.canonical_name AS manufacturer,
  pg.canonical_name AS product_group,
  am.description,
  am.ean,
  cp.published_at,
  3 AS schema_version
FROM v_catalog_searchable s
JOIN catalog_artifacts ca ON ca.catalog_artifact_id = s.catalog_artifact_id
JOIN catalog_publications cp ON cp.publication_id = s.publication_id
JOIN artifact_versions av ON av.version_id = s.version_id
JOIN products p ON p.product_id = s.product_id
LEFT JOIN artifact_metadata am ON am.catalog_artifact_id = ca.catalog_artifact_id
LEFT JOIN manufacturers m ON m.manufacturer_id = COALESCE(am.manufacturer_id, p.manufacturer_id)
LEFT JOIN product_groups pg ON pg.product_group_id = COALESCE(am.product_group_id, p.product_group_id)
JOIN v_validation_visible vv ON vv.version_id = av.version_id
LEFT JOIN validation_label_policy lp
  ON lp.validation_level = vv.validation_level AND lp.active = 1
LEFT JOIN blob_objects b
  ON b.blob_id = av.blob_id AND b.sha256 = av.sha256 AND b.size_bytes = av.size_bytes
WHERE ${where.join("\n  AND ")}
ORDER BY ca.filename_key_v1 ASC, ca.catalog_artifact_id ASC
LIMIT ?`;
}

export async function searchCatalog(
  input: CatalogSearchInput,
  options: { db: CatalogD1Database; cursorSecret?: string; now?: number },
): Promise<CatalogSearchPage> {
  const filters = normalizeFilters(input);
  const limit = parseLimit(input.limit);
  const filterDigest = await digestCatalogFilters({ ...filters, limit });
  let after: { filenameKey: string; artifactId: string } | null = null;

  if (input.cursor) {
    if (!options.cursorSecret) {
      throw new CatalogRepositoryError("CURSOR_NOT_CONFIGURED", "Secure pagination is not configured.");
    }
    const cursor = await decodeCatalogCursor(input.cursor, options.cursorSecret, filterDigest);
    after = { filenameKey: cursor.afterFilenameKey, artifactId: cursor.afterArtifactId };
  }

  const bindings: Array<string | number | null> = [];
  if (filters.partKey !== null) bindings.push(filters.partKey);
  if (filters.filenamePrefixKey !== null) {
    bindings.push(filters.filenamePrefixKey, lexicographicPrefixSuccessor(filters.filenamePrefixKey));
  }
  if (filters.manufacturer !== null) bindings.push(filters.manufacturer);
  if (after) bindings.push(after.filenameKey, after.filenameKey, after.artifactId);
  bindings.push(limit + 1);

  const result = await options.db.prepare(buildSql(filters, after !== null)).bind(...bindings).all<CatalogSearchRow>();
  if (!result.success || !Array.isArray(result.results)) {
    throw new CatalogRepositoryError("CATALOG_QUERY_FAILED", "The catalogue query could not be completed.");
  }

  const hasMore = result.results.length > limit;
  const items = hasMore ? result.results.slice(0, limit) : result.results;
  let nextCursor: string | null = null;
  if (hasMore) {
    if (!options.cursorSecret) {
      throw new CatalogRepositoryError("CURSOR_NOT_CONFIGURED", "Secure pagination is not configured.");
    }
    const last = items[items.length - 1];
    nextCursor = await encodeCatalogCursor({
      filters: filterDigest,
      afterFilenameKey: last.filename_key_v1,
      afterArtifactId: last.catalog_artifact_id,
      expiresAt: (options.now ?? Date.now()) + CURSOR_TTL_MS,
    }, options.cursorSecret);
  }
  return { items, next_cursor: nextCursor, page_size: limit };
}
