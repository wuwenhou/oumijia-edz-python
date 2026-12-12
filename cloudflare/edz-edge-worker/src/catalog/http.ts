import { InvalidCatalogCursorError, StaleCatalogCursorError } from "./cursor";
import { CatalogInputError } from "./normalization";
import {
  CatalogRepositoryError,
  searchCatalog,
  type CatalogD1Database,
  type CatalogSearchInput,
} from "./repository";

export interface CatalogHttpEnv {
  DB?: CatalogD1Database;
  CURSOR_HMAC_SECRET?: string;
}

export type CatalogHttpResult = {
  status: number;
  data: unknown;
  error: {
    code: string;
    message: string;
    retryable: boolean;
    details: Record<string, unknown> | null;
  } | null;
};

function oneParameter(url: URL, name: string): string | undefined {
  const values = url.searchParams.getAll(name);
  if (values.length > 1) {
    throw new CatalogInputError("INVALID_QUERY", `Query parameter '${name}' must appear once at most.`);
  }
  return values[0] ?? undefined;
}

/**
 * Call only after the License-Key-backed customer session has been authenticated.
 * The session token format is deliberately not fixed until AGENT-02 approves it.
 */
export async function handleCatalogSearch(
  request: Request,
  env: CatalogHttpEnv,
): Promise<CatalogHttpResult> {
  if (!env.DB) {
    return {
      status: 503,
      data: null,
      error: {
        code: "DEPENDENCY_UNAVAILABLE",
        message: "The catalogue database is not configured.",
        retryable: true,
        details: null,
      },
    };
  }

  try {
    const url = new URL(request.url);
    if (oneParameter(url, "q") !== undefined) {
      throw new CatalogInputError(
        "UNSUPPORTED_QUERY_MODE",
        "Use part_key, filename_prefix, or manufacturer. Unbounded text search is not enabled.",
      );
    }

    const input: CatalogSearchInput = {
      partKey: oneParameter(url, "part_key"),
      filenamePrefix: oneParameter(url, "filename_prefix"),
      manufacturer: oneParameter(url, "manufacturer"),
      cursor: oneParameter(url, "cursor"),
    };

    const limitValue = oneParameter(url, "limit");
    if (limitValue !== undefined) {
      if (!/^[0-9]{1,3}$/.test(limitValue)) {
        throw new CatalogInputError("INVALID_LIMIT", "limit must be a whole number.");
      }
      input.limit = Number(limitValue);
    }

    const page = await searchCatalog(input, {
      db: env.DB,
      cursorSecret: env.CURSOR_HMAC_SECRET,
    });
    return { status: 200, data: page, error: null };
  } catch (error) {
    if (error instanceof StaleCatalogCursorError) {
      return {
        status: 410,
        data: null,
        error: {
          code: "SNAPSHOT_REQUIRED",
          message: "The catalogue changed between pages. Start a new search.",
          retryable: false,
          details: null,
        },
      };
    }

    if (error instanceof InvalidCatalogCursorError) {
      return {
        status: 400,
        data: null,
        error: {
          code: "INVALID_CURSOR",
          message: "The catalogue cursor is invalid, expired, or bound to different filters.",
          retryable: false,
          details: null,
        },
      };
    }

    if (error instanceof CatalogInputError || error instanceof CatalogRepositoryError) {
      const status = error.code === "CATALOG_QUERY_FAILED" || error.code === "CURSOR_NOT_CONFIGURED" ? 503 : 400;
      return {
        status,
        data: null,
        error: {
          code: error.code,
          message: error.message,
          retryable: status === 503,
          details: null,
        },
      };
    }

    return {
      status: 500,
      data: null,
      error: {
        code: "INTERNAL",
        message: "An unexpected internal error occurred.",
        retryable: true,
        details: null,
      },
    };
  }
}
