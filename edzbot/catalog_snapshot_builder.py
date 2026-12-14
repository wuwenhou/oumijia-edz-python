"""Build a local Windows catalog snapshot from a read-only M1 SQLite copy.

This command is deliberately offline. It does not contact D1/R2, publish objects,
change source rows, or enable a Worker route. It refuses to build unless the
historical filename-key audit is an exact MATCH.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from edzbot.filename_key_audit import audit_database
from edzbot.filename_key_v1 import stored_key_v1, wire_key_v1, _lower_scalar_table


class SnapshotBuildError(RuntimeError):
    """Fail-closed error while preparing a local-only customer snapshot."""


SNAPSHOT_SCHEMA_VERSION = 3
CONTRACT_VERSION = "m3-snapshot-v1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
CLIENT_VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
WATERMARK_RE = re.compile(r"^w1_[A-Za-z0-9_-]{43}$")
MAX_SAFE_INTEGER = 9_007_199_254_740_991
PAYLOAD_REF_RE = re.compile(r"^pr1_[A-Za-z0-9_-]{22}$")

CATALOG_RECORDS_DDL = """
CREATE TABLE catalog_records(
    rowid INTEGER PRIMARY KEY,
    record_id TEXT NOT NULL UNIQUE,
    version_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    publication_id TEXT,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    part_key TEXT NOT NULL,
    part_key_norm TEXT NOT NULL,
    filename TEXT NOT NULL,
    filename_key_v1 TEXT NOT NULL,
    manufacturer_id TEXT,
    manufacturer_name TEXT,
    manufacturer_norm TEXT,
    product_group_id TEXT,
    product_group_name TEXT,
    description TEXT,
    description_norm TEXT,
    ean TEXT,
    metadata_state TEXT NOT NULL DEFAULT 'MISSING',
    validation_level TEXT NOT NULL DEFAULT 'Unknown',
    validation_result TEXT,
    eplan_version_build TEXT,
    availability TEXT NOT NULL DEFAULT 'Unknown',
    download_capable INTEGER NOT NULL DEFAULT 0,
    is_current_selected INTEGER NOT NULL DEFAULT 0,
    selection_state TEXT,
    relation_type TEXT NOT NULL DEFAULT 'Related',
    is_conflict_hidden INTEGER NOT NULL DEFAULT 0,
    is_withdrawn INTEGER NOT NULL DEFAULT 0,
    withdrawn_reason TEXT,
    updated_at TEXT NOT NULL DEFAULT ''
)
"""

INSERT_COLUMNS = (
    "record_id,version_id,product_id,artifact_id,publication_id,sha256,size_bytes,"
    "part_key,part_key_norm,filename,filename_key_v1,manufacturer_id,manufacturer_name,"
    "manufacturer_norm,product_group_id,product_group_name,description,description_norm,"
    "ean,metadata_state,validation_level,validation_result,eplan_version_build,availability,"
    "download_capable,is_current_selected,selection_state,relation_type,is_conflict_hidden,"
    "is_withdrawn,withdrawn_reason,updated_at"
)
INSERT_SQL = "INSERT INTO catalog_records (" + INSERT_COLUMNS + ") VALUES (" + ",".join("?" for _ in range(32)) + ")"

PROJECTION_SQL = """
WITH eligible AS (
    SELECT DISTINCT catalog_artifact_id, publication_id, version_id
    FROM v_catalog_searchable
)
SELECT
    e.catalog_artifact_id AS artifact_id,
    e.publication_id AS publication_id,
    e.version_id AS version_id,
    l.product_id AS product_id,
    l.relation_type AS relation_type,
    ca.filename_original AS filename_original,
    ca.filename_key_v1 AS filename_key_storage,
    ca.updated_at AS artifact_updated_at,
    cp.updated_at AS publication_updated_at,
    av.sha256 AS sha256,
    av.size_bytes AS size_bytes,
    p.eplan_part_key AS part_key,
    p.updated_at AS product_updated_at,
    COALESCE(am.manufacturer_id, p.manufacturer_id) AS manufacturer_id,
    m.canonical_name AS manufacturer_name,
    COALESCE(am.product_group_id, p.product_group_id) AS product_group_id,
    pg.canonical_name AS product_group_name,
    COALESCE(NULLIF(am.description, ''), NULLIF(p.description, '')) AS description,
    COALESCE(NULLIF(am.ean, ''), NULLIF(p.ean, '')) AS ean,
    COALESCE(am.metadata_state, 'MISSING') AS metadata_state,
    am.updated_at AS metadata_updated_at,
    vv.validation_level AS validation_level,
    CASE WHEN EXISTS (
        SELECT 1 FROM v_catalog_downloadable d WHERE d.version_id = e.version_id
    ) THEN 1 ELSE 0 END AS version_downloadable,
    b.object_state AS blob_state,
    CASE WHEN EXISTS (
        SELECT 1 FROM source_locations sl
        WHERE sl.version_id = e.version_id AND sl.availability_state = 'AVAILABLE'
    ) THEN 1 ELSE 0 END AS recoverable_source_available,
    CASE WHEN EXISTS (
        SELECT 1 FROM r2_fill_jobs j
        WHERE j.blob_id = av.blob_id AND j.job_state = 'QUEUED'
    ) THEN 1 ELSE 0 END AS refill_job_queued,
    CASE WHEN EXISTS (
        SELECT 1 FROM catalog_quarantine q
        WHERE q.entity_type = 'product'
          AND q.entity_id = l.product_id
          AND q.resolved_at IS NULL
    ) THEN 1 ELSE 0 END AS product_quarantined,
    cs.selected_version_id AS selected_version_id,
    cs.selection_state AS selection_state
FROM eligible e
JOIN catalog_artifacts ca
  ON ca.catalog_artifact_id = e.catalog_artifact_id
JOIN catalog_publications cp
  ON cp.publication_id = e.publication_id
JOIN artifact_versions av
  ON av.version_id = e.version_id
 AND av.catalog_artifact_id = e.catalog_artifact_id
JOIN artifact_product_links l
  ON l.catalog_artifact_id = e.catalog_artifact_id
 AND l.relation_type IN ('PRIMARY', 'RELATED')
JOIN products p
  ON p.product_id = l.product_id
LEFT JOIN artifact_metadata am
  ON am.catalog_artifact_id = ca.catalog_artifact_id
LEFT JOIN manufacturers m
  ON m.manufacturer_id = COALESCE(am.manufacturer_id, p.manufacturer_id)
LEFT JOIN product_groups pg
  ON pg.product_group_id = COALESCE(am.product_group_id, p.product_group_id)
JOIN v_validation_visible vv
  ON vv.version_id = av.version_id
LEFT JOIN blob_objects b
  ON b.blob_id = av.blob_id
 AND b.sha256 = av.sha256
 AND b.size_bytes = av.size_bytes
LEFT JOIN v_product_current_selection cs
  ON cs.product_id = l.product_id
ORDER BY e.version_id COLLATE BINARY, l.product_id COLLATE BINARY
"""


def _basename(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise SnapshotBuildError("INVALID_FILENAME_ORIGINAL")
    name = value[max(value.rfind("/"), value.rfind("\\")) + 1 :]
    if not name:
        raise SnapshotBuildError("INVALID_FILENAME_BASENAME")
    return name


def normalize_search_text_v1(value: str | None) -> str:
    """Candidate matching Windows SearchTextNormalizer semantics, bounded to 1024 UTF-16 units."""
    if not value:
        return ""
    bounded: list[str] = []
    units = 0
    for scalar in value:
        scalar_units = 2 if ord(scalar) > 0xFFFF else 1
        if units + scalar_units > 1024:
            break
        bounded.append(scalar)
        units += scalar_units
    decomposed = unicodedata.normalize("NFD", "".join(bounded))
    output: list[str] = []
    for scalar in decomposed:
        if unicodedata.category(scalar) == "Mn":
            continue
        if scalar in {"Đ", "đ"}:
            scalar = "d"
        output.append(_lower_scalar_table(scalar))
    return unicodedata.normalize("NFC", "".join(output))


def _required_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or ":" in value:
        raise SnapshotBuildError("INVALID_PROJECTION_ID_COMPONENT:" + field)
    value.encode("utf-8", errors="strict")
    return value


def _positive_safe_integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value > MAX_SAFE_INTEGER:
        raise SnapshotBuildError("INVALID_" + field.upper())
    return value


def _availability(
    blob_state: str | None,
    *,
    version_downloadable: bool,
    recoverable_source_available: bool,
    refill_job_queued: bool,
) -> str:
    if version_downloadable:
        return "Available"
    if blob_state in {"UPLOAD_PENDING", "UPLOADING", "VERIFYING"}:
        return "PendingCache"
    if blob_state == "ABSENT":
        return "PendingCache" if recoverable_source_available else "Unavailable"
    if blob_state == "DELETE_PENDING":
        return (
            "PendingCache"
            if recoverable_source_available and refill_job_queued
            else "Unavailable"
        )
    return "Unavailable"


def _updated_at(*values: str | None) -> str:
    usable = [value for value in values if isinstance(value, str) and value]
    return max(usable) if usable else ""


def _project_row(row: sqlite3.Row) -> dict[str, Any]:
    artifact_id = _required_id(row["artifact_id"], "artifact_id")
    publication_id = _required_id(row["publication_id"], "publication_id")
    version_id = _required_id(row["version_id"], "version_id")
    product_id = _required_id(row["product_id"], "product_id")
    relation = row["relation_type"]
    if relation not in {"PRIMARY", "RELATED"}:
        raise SnapshotBuildError("UNKNOWN_RELATION_TYPE")
    record_id = version_id + ":" + product_id

    filename_original = row["filename_original"]
    filename = _basename(filename_original)
    expected_storage_key = stored_key_v1(filename_original)
    if row["filename_key_storage"] != expected_storage_key:
        raise SnapshotBuildError("HISTORICAL_FILENAME_KEY_MISMATCH")
    filename_wire_key = wire_key_v1(filename_original)

    sha256 = row["sha256"]
    if not isinstance(sha256, str) or not SHA256_RE.fullmatch(sha256):
        raise SnapshotBuildError("INVALID_SHA256")
    size_bytes = _positive_safe_integer(row["size_bytes"], "size_bytes")

    part_key = row["part_key"]
    if not isinstance(part_key, str) or not part_key:
        raise SnapshotBuildError("INVALID_PART_KEY")

    conflict_hidden = relation == "RELATED" and bool(row["product_quarantined"])
    if relation == "PRIMARY" and bool(row["product_quarantined"]):
        raise SnapshotBuildError("PRIMARY_PRODUCT_QUARANTINED")

    version_downloadable = bool(row["version_downloadable"])
    download_capable = version_downloadable and not conflict_hidden
    availability = _availability(
        row["blob_state"],
        version_downloadable=version_downloadable,
        recoverable_source_available=bool(row["recoverable_source_available"]),
        refill_job_queued=bool(row["refill_job_queued"]),
    )

    validation_level_map = {
        "SOURCE_ORIGINAL": "SourceOriginal",
        "STRUCTURAL_ONLY": "StructuralOnly",
        "EPLAN_APPROVED": "EplanApproved",
    }
    validation_level = validation_level_map.get(row["validation_level"])
    if validation_level is None:
        raise SnapshotBuildError("INVALID_VALIDATION_LEVEL")

    manufacturer_name = row["manufacturer_name"]
    product_group_name = row["product_group_name"]
    description = row["description"]
    ean = row["ean"]
    selected_version_id = row["selected_version_id"]

    return {
        "record_id": record_id,
        "version_id": version_id,
        "product_id": product_id,
        "artifact_id": artifact_id,
        "publication_id": publication_id,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "part_key": part_key,
        "part_key_norm": normalize_search_text_v1(part_key),
        "filename": filename,
        "filename_key_v1": filename_wire_key,
        "manufacturer_id": row["manufacturer_id"],
        "manufacturer_name": manufacturer_name,
        "manufacturer_norm": normalize_search_text_v1(manufacturer_name),
        "product_group_id": row["product_group_id"],
        "product_group_name": product_group_name,
        "description": description,
        "description_norm": normalize_search_text_v1(description),
        "ean": ean,
        "metadata_state": row["metadata_state"] or "MISSING",
        "validation_level": validation_level,
        "validation_result": "PASS",
        # Exact EPLAN version/build presentation is still an acceptance item.
        "eplan_version_build": None,
        "availability": availability,
        "download_capable": int(download_capable),
        "is_current_selected": int(selected_version_id == version_id),
        "selection_state": row["selection_state"],
        "relation_type": "Primary" if relation == "PRIMARY" else "Related",
        "is_conflict_hidden": int(conflict_hidden),
        "is_withdrawn": 0,
        "withdrawn_reason": None,
        "updated_at": _updated_at(
            row["artifact_updated_at"],
            row["publication_updated_at"],
            row["product_updated_at"],
            row["metadata_updated_at"],
        ),
    }


def materialize_customer_records(database: str | Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read a local M1 copy and return deterministic customer projection rows."""
    source = Path(database).expanduser().resolve(strict=True)
    if not source.is_file():
        raise SnapshotBuildError("DATABASE_NOT_A_FILE")

    audit = audit_database(source)
    if audit["status"] != "MATCH":
        raise SnapshotBuildError(
            "HISTORICAL_FILENAME_KEY_AUDIT_" + str(audit["status"])
        )

    uri = source.as_uri() + "?mode=ro"
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("BEGIN")

        try:
            raw_rows = connection.execute(PROJECTION_SQL).fetchall()
        except sqlite3.Error as exc:
            raise SnapshotBuildError("PROJECTION_SCHEMA_OR_QUERY_ERROR:" + str(exc)) from exc

        projected = [_project_row(row) for row in raw_rows]
        by_id: dict[str, dict[str, Any]] = {}
        for row in projected:
            if row["record_id"] in by_id:
                raise SnapshotBuildError("DUPLICATE_RECORD_ID")
            by_id[row["record_id"]] = row

        records = sorted(
            by_id.values(),
            key=lambda item: item["record_id"].encode("utf-8", errors="strict"),
        )
        if not records:
            raise SnapshotBuildError("EMPTY_CUSTOMER_PROJECTION")

        return records, audit
    finally:
        if connection is not None:
            try:
                connection.rollback()
            finally:
                connection.close()


def _validate_manifest_inputs(
    snapshot_id: str,
    generation: int,
    min_client_version: str,
    data_watermark: str,
    max_rows: int,
) -> None:
    if not SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise SnapshotBuildError("INVALID_SNAPSHOT_ID")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise SnapshotBuildError("INVALID_GENERATION")
    if not CLIENT_VERSION_RE.fullmatch(min_client_version):
        raise SnapshotBuildError("INVALID_MIN_CLIENT_VERSION")
    if not WATERMARK_RE.fullmatch(data_watermark):
        raise SnapshotBuildError("INVALID_OPAQUE_WATERMARK")
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1:
        raise SnapshotBuildError("INVALID_MAX_ROWS")


def _create_sqlite_shard(path: Path, rows: list[dict[str, Any]]) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA page_size=4096")
        connection.execute(CATALOG_RECORDS_DDL)
        connection.executemany(
            INSERT_SQL,
            [
                tuple(row[column] for column in INSERT_COLUMNS.split(","))
                for row in rows
            ],
        )
        connection.commit()
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise SnapshotBuildError("SHARD_INTEGRITY_FAILED")
        connection.execute("VACUUM")
    finally:
        connection.close()


def _zip_shard(sqlite_path: Path, zip_path: Path, entry_name: str) -> None:
    info = zipfile.ZipInfo(entry_name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    with zipfile.ZipFile(
        zip_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
        strict_timestamps=True,
    ) as archive:
        archive.writestr(info, sqlite_path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def _new_payload_ref() -> str:
    """Generate a random 128-bit versioned opaque shard reference."""
    encoded = base64.urlsafe_b64encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")
    return "pr1_" + encoded


def _validate_payload_refs(values: Iterable[str] | None, shard_count: int) -> list[str]:
    refs = list(values) if values is not None else [_new_payload_ref() for _ in range(shard_count)]
    if len(refs) != shard_count:
        raise SnapshotBuildError("PAYLOAD_REF_COUNT_MISMATCH")
    if any(not isinstance(value, str) or not PAYLOAD_REF_RE.fullmatch(value) for value in refs):
        raise SnapshotBuildError("INVALID_PAYLOAD_REF")
    if len(set(refs)) != len(refs):
        raise SnapshotBuildError("DUPLICATE_PAYLOAD_REF")
    return refs


def build_local_snapshot(
    database: str | Path,
    output_dir: str | Path,
    *,
    snapshot_id: str,
    generation: int,
    min_client_version: str,
    data_watermark: str,
    max_rows: int,
    previous_snapshot_id: str | None = None,
    generated_at: datetime | None = None,
    payload_refs: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Build a ZIP-Deflate snapshot directory without network or database writes."""
    _validate_manifest_inputs(snapshot_id, generation, min_client_version, data_watermark, max_rows)
    records, audit = materialize_customer_records(database)
    shard_count = (len(records) + max_rows - 1) // max_rows
    resolved_payload_refs = _validate_payload_refs(payload_refs, shard_count)

    if previous_snapshot_id is not None and not SNAPSHOT_ID_RE.fullmatch(previous_snapshot_id):
        raise SnapshotBuildError("INVALID_PREVIOUS_SNAPSHOT_ID")

    generated = generated_at or datetime.now(timezone.utc)
    if generated.tzinfo is None or generated.utcoffset() != timezone.utc.utcoffset(generated):
        raise SnapshotBuildError("GENERATED_AT_MUST_BE_UTC")
    generated_text = generated.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

    parent = Path(output_dir).expanduser().resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    final_dir = Path(output_dir).expanduser().resolve()
    if final_dir.exists():
        raise SnapshotBuildError("OUTPUT_DIRECTORY_ALREADY_EXISTS")

    temp_dir = Path(tempfile.mkdtemp(prefix="." + final_dir.name + ".building-", dir=parent))
    try:
        shards: list[dict[str, Any]] = []
        for shard_number, offset in enumerate(range(0, len(records), max_rows)):
            chunk = records[offset : offset + max_rows]
            sqlite_path = temp_dir / ("shard-" + str(shard_number).zfill(5) + ".sqlite")
            zip_path = temp_dir / ("shard-" + str(shard_number).zfill(5) + ".zip")
            _create_sqlite_shard(sqlite_path, chunk)
            entry_name = "shard-" + str(shard_number).zfill(5) + ".sqlite"
            _zip_shard(sqlite_path, zip_path, entry_name)
            payload = zip_path.read_bytes()
            shards.append({
                "number": shard_number,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size_bytes": len(payload),
                "row_count": len(chunk),
                "codec": "zip-deflate",
                "payload_ref": resolved_payload_refs[shard_number],
            })
            sqlite_path.unlink()

        total_bytes = sum(item["size_bytes"] for item in shards)
        manifest = {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "contract_version": CONTRACT_VERSION,
            "snapshot_id": snapshot_id,
            "generation": generation,
            "generated_at_utc": generated_text,
            "record_count": len(records),
            "total_bytes": total_bytes,
            "previous_snapshot_id": previous_snapshot_id,
            "min_client_version": min_client_version,
            "data_watermark": data_watermark,
            "shards": shards,
        }
        manifest_bytes = json.dumps(
            manifest,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        (temp_dir / "manifest.json").write_bytes(manifest_bytes)
        report = {
            "status": "BUILT_LOCAL_ONLY",
            "snapshot_id": snapshot_id,
            "record_count": len(records),
            "shard_count": len(shards),
            "total_bytes": total_bytes,
            "manifest_sha256": manifest_sha256,
            "historical_key_audit_digest": audit["audit_digest_sha256"],
            "historical_key_audit_status": audit["status"],
            "remote_operations": [],
            "database_mutations": [],
            "production_actions": [],
        }
        (temp_dir / "build-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_dir, final_dir)
        return report
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a local Windows catalog snapshot from a read-only M1 SQLite copy."
    )
    parser.add_argument("--database", required=True, help="Local M1 SQLite copy; never a remote/production URI.")
    parser.add_argument("--output", required=True, help="New output directory; it must not already exist.")
    parser.add_argument("--snapshot-id", default="local-" + uuid.uuid4().hex[:24])
    parser.add_argument("--generation", type=int, default=1)
    parser.add_argument("--min-client-version", required=True, help="Canonical MAJOR.MINOR.PATCH.BUILD.")
    parser.add_argument("--data-watermark", required=True, help="Versioned w1_ HMAC-SHA-256 token from the trusted watermark helper.")
    parser.add_argument("--max-rows", type=int, required=True, help="Caller-selected local shard row cap; not a production limit.")
    parser.add_argument("--previous-snapshot-id", default=None)
    args = parser.parse_args(argv)

    try:
        report = build_local_snapshot(
            args.database,
            args.output,
            snapshot_id=args.snapshot_id,
            generation=args.generation,
            min_client_version=args.min_client_version,
            data_watermark=args.data_watermark,
            max_rows=args.max_rows,
            previous_snapshot_id=args.previous_snapshot_id,
        )
    except (SnapshotBuildError, OSError, ValueError, sqlite3.Error) as exc:
        print(json.dumps({"status": "BUILD_FAILED", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 3

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
