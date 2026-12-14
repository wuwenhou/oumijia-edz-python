"""Read-only compatibility audit for historical catalog_artifacts filename keys.

This module deliberately has no repair/backfill operation. It opens SQLite in
mode=ro, enables query_only, and compares persisted values with filename_key_v1
computed by the pinned Unicode 15.1 contract.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import quote

from edzbot.filename_key_v1 import CONTRACT, PREFIX, stored_key_v1, wire_key_v1

ASCII_LOWER = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)


class FilenameKeyAuditError(RuntimeError):
    """Raised when an input database cannot be safely audited."""


def _database_uri(path: Path) -> str:
    resolved = path.expanduser().resolve(strict=True)
    if not resolved.is_file():
        raise FilenameKeyAuditError("DATABASE_NOT_A_FILE")
    # Path.as_uri correctly handles Windows drive letters and reserved chars.
    return resolved.as_uri() + "?mode=ro"


def _legacy_reason(filename: str, stored: str, expected: str) -> str:
    if stored == wire_key_v1(filename):
        return "STORED_WITH_WIRE_SENTINEL"

    basename = filename[max(filename.rfind("/"), filename.rfind(chr(92))) + 1 :]
    nfc = unicodedata.normalize("NFC", basename)
    if stored == nfc.lower() and stored != expected:
        return "PYTHON_FULL_LOWER_LEGACY"
    if stored == nfc.translate(ASCII_LOWER) and stored != expected:
        return "SQLITE_ASCII_LOWER_LEGACY"
    return "KEY_MISMATCH"


def _digest_value(value: Any) -> Any:
    """Convert SQLite scalar values to a stable JSON-safe representation."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"sqlite_blob_hex": bytes(value).hex()}
    return {"unsupported_python_type": type(value).__name__}


def audit_database(database: str | Path, *, max_samples: int = 25) -> dict[str, Any]:
    """Audit every catalog_artifacts row without modifying the SQLite database.

    A deterministic digest covers (catalog_artifact_id, filename_original,
    stored filename_key_v1, expected key, classification) in BINARY ID order.
    Only a bounded number of mismatch samples are returned.
    """
    if not isinstance(max_samples, int) or isinstance(max_samples, bool) or max_samples < 0:
        raise ValueError("max_samples must be a non-negative integer")

    path = Path(database)
    uri = _database_uri(path)
    connection: sqlite3.Connection | None = None

    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("BEGIN")

        columns = {
            row[1]
            for row in connection.execute('PRAGMA table_info("catalog_artifacts")')
        }
        required = {"catalog_artifact_id", "filename_original", "filename_key_v1"}
        missing = sorted(required - columns)
        if missing:
            raise FilenameKeyAuditError("CATALOG_ARTIFACTS_SCHEMA_MISSING:" + ",".join(missing))

        query = """
            SELECT catalog_artifact_id, filename_original, filename_key_v1
            FROM catalog_artifacts
            ORDER BY catalog_artifact_id COLLATE BINARY
        """
        cursor = connection.execute(query)
        digest = hashlib.sha256()
        total = matched = mismatched = invalid = 0
        reason_counts: dict[str, int] = {}
        samples: list[dict[str, str | None]] = []

        for artifact_id, filename, stored in cursor:
            total += 1
            reason: str | None = None
            expected: str | None = None

            if not isinstance(artifact_id, str) or not artifact_id:
                reason = "INVALID_ARTIFACT_ID"
            elif not isinstance(filename, str) or not filename:
                reason = "INVALID_FILENAME_ORIGINAL"
            elif not isinstance(stored, str) or not stored:
                reason = "INVALID_STORED_FILENAME_KEY"
            else:
                try:
                    expected = stored_key_v1(filename)
                except (TypeError, ValueError, UnicodeError):
                    reason = "INVALID_FILENAME_ORIGINAL"
                else:
                    if stored == expected:
                        matched += 1
                    else:
                        reason = _legacy_reason(filename, stored, expected)

            if reason is not None:
                mismatched += 1
                invalid += int(reason.startswith("INVALID_"))
                reason_counts[reason] = reason_counts.get(reason, 0) + 1
                if len(samples) < max_samples:
                    samples.append(
                        {
                            "catalog_artifact_id": artifact_id if isinstance(artifact_id, str) else None,
                            "reason": reason,
                            "stored_filename_key_v1": stored if isinstance(stored, str) else None,
                            "expected_filename_key_v1": expected,
                        }
                    )

            digest_record = {
                "catalog_artifact_id": _digest_value(artifact_id),
                "filename_original": _digest_value(filename),
                "stored_filename_key_v1": _digest_value(stored),
                "expected_filename_key_v1": expected,
                "reason": reason,
            }
            encoded = json.dumps(
                digest_record,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8", errors="surrogatepass")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)

        if total == 0:
            status = "EMPTY_CATALOG"
        elif mismatched:
            status = "REQUIRES_REVIEW"
        else:
            status = "MATCH"

        return {
            "audit_version": 1,
            "status": status,
            "read_only": True,
            "database": str(path.expanduser().resolve()),
            "table": "catalog_artifacts",
            "key_contract": {
                "unicode_version": CONTRACT["unicode_version"],
                "lowercase_ranges_sha256": CONTRACT["lowercase_ranges_sha256"],
                "wire_prefix": PREFIX,
                "storage_form": "prefixless",
                "sql_comparison": "BINARY",
            },
            "total_rows": total,
            "matched_rows": matched,
            "mismatched_rows": mismatched,
            "invalid_rows": invalid,
            "mismatch_reasons": dict(sorted(reason_counts.items())),
            "audit_digest_sha256": digest.hexdigest(),
            "sample_limit": max_samples,
            "samples": samples,
            "actions_taken": [],
        }
    except sqlite3.Error as exc:
        raise FilenameKeyAuditError("SQLITE_READ_ONLY_AUDIT_FAILED:" + str(exc)) from exc
    finally:
        if connection is not None:
            try:
                connection.rollback()
            finally:
                connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only audit of historical filename_key_v1 values in a local SQLite DB."
    )
    parser.add_argument("--database", required=True, help="Path to a local SQLite database file.")
    parser.add_argument(
        "--max-samples",
        type=int,
        default=25,
        help="Maximum mismatch samples included in JSON output (default: 25).",
    )
    args = parser.parse_args(argv)

    try:
        report = audit_database(args.database, max_samples=args.max_samples)
    except (FilenameKeyAuditError, ValueError, OSError) as exc:
        print(
            json.dumps({"status": "AUDIT_ERROR", "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 3

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["status"] == "EMPTY_CATALOG":
        return 4
    return 2 if report["mismatched_rows"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
