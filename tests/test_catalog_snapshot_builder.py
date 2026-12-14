"""Synthetic local tests for the read-only M1 -> Windows snapshot builder."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from datetime import datetime, timezone

from edzbot.catalog_snapshot_builder import (
    SnapshotBuildError,
    build_local_snapshot,
    normalize_search_text_v1,
)
from edzbot.filename_key_v1 import stored_key_v1


def create_m1_fixture(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE catalog_artifacts(
                catalog_artifact_id TEXT PRIMARY KEY,
                filename_original TEXT NOT NULL,
                filename_key_v1 TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE catalog_publications(
                publication_id TEXT PRIMARY KEY,
                catalog_artifact_id TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE artifact_versions(
                version_id TEXT PRIMARY KEY,
                catalog_artifact_id TEXT NOT NULL,
                blob_id TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL
            );
            CREATE TABLE artifact_product_links(
                catalog_artifact_id TEXT NOT NULL,
                product_id TEXT NOT NULL,
                relation_type TEXT NOT NULL
            );
            CREATE TABLE products(
                product_id TEXT PRIMARY KEY,
                eplan_part_key TEXT NOT NULL,
                manufacturer_id TEXT,
                product_group_id TEXT,
                description TEXT,
                ean TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE artifact_metadata(
                catalog_artifact_id TEXT PRIMARY KEY,
                manufacturer_id TEXT,
                product_group_id TEXT,
                description TEXT,
                ean TEXT,
                metadata_state TEXT,
                updated_at TEXT
            );
            CREATE TABLE manufacturers(
                manufacturer_id TEXT PRIMARY KEY,
                canonical_name TEXT NOT NULL,
                normalized_name TEXT NOT NULL
            );
            CREATE TABLE product_groups(
                product_group_id TEXT PRIMARY KEY,
                canonical_name TEXT NOT NULL
            );
            CREATE TABLE validation_visible(version_id TEXT, validation_level TEXT);
            CREATE TABLE eligible_anchors(catalog_artifact_id TEXT, publication_id TEXT, version_id TEXT);
            CREATE TABLE downloadable_versions(version_id TEXT);
            CREATE TABLE blob_objects(blob_id TEXT, sha256 TEXT, size_bytes INTEGER, object_state TEXT);
            CREATE TABLE source_locations(version_id TEXT, availability_state TEXT);
            CREATE TABLE r2_fill_jobs(blob_id TEXT, job_state TEXT);
            CREATE TABLE catalog_quarantine(entity_type TEXT, entity_id TEXT, resolved_at TEXT);
            CREATE TABLE product_current_selection(product_id TEXT, selected_version_id TEXT, selection_state TEXT);

            CREATE VIEW v_catalog_searchable AS
            SELECT e.catalog_artifact_id, e.publication_id, e.version_id, l.product_id
            FROM eligible_anchors e
            JOIN artifact_product_links l
              ON l.catalog_artifact_id=e.catalog_artifact_id
             AND l.relation_type='PRIMARY';
            CREATE VIEW v_catalog_downloadable AS
            SELECT d.version_id FROM downloadable_versions d;
            CREATE VIEW v_validation_visible AS
            SELECT version_id, validation_level FROM validation_visible;
            CREATE VIEW v_latest_validation AS
            SELECT version_id, validation_type, result, evidence_id
            FROM latest_validation;
            CREATE VIEW v_product_current_selection AS
            SELECT product_id, selected_version_id, selection_state
            FROM product_current_selection;
            CREATE TABLE latest_validation(
                version_id TEXT,
                validation_type TEXT,
                result TEXT,
                evidence_id TEXT
            );
            """
        )

        filename = r"D:\EDZ\ĐỘNG CƠ.edz"
        connection.execute(
            "INSERT INTO catalog_artifacts VALUES(?,?,?,?)",
            ("artifact-1", filename, stored_key_v1(filename), "2026-12-01T00:00:00Z"),
        )
        connection.execute(
            "INSERT INTO catalog_publications VALUES(?,?,?)",
            ("publication-1", "artifact-1", "2026-12-02T00:00:00Z"),
        )
        connection.execute(
            "INSERT INTO artifact_versions VALUES(?,?,?,?,?)",
            ("version-1", "artifact-1", "blob-1", "a" * 64, 12345),
        )
        connection.executemany(
            "INSERT INTO artifact_product_links VALUES(?,?,?)",
            [
                ("artifact-1", "product-primary", "PRIMARY"),
                ("artifact-1", "product-related", "RELATED"),
            ],
        )
        connection.executemany(
            "INSERT INTO products VALUES(?,?,?,?,?,?,?)",
            [
                ("product-primary", "6ES7-215-1", "manufacturer-1", "group-1", "Động cơ chính", "12345678", "2026-12-03T00:00:00Z"),
                ("product-related", "6ES7-215-2", "manufacturer-1", "group-1", "Động cơ liên quan", "87654321", "2026-12-03T00:00:00Z"),
            ],
        )
        connection.execute(
            "INSERT INTO artifact_metadata VALUES(?,?,?,?,?,?,?)",
            ("artifact-1", None, None, None, None, "MISSING", "2026-12-04T00:00:00Z"),
        )
        connection.execute(
            "INSERT INTO manufacturers VALUES(?,?,?)",
            ("manufacturer-1", "ĐIỆN HÀ NỘI", "dien ha noi"),
        )
        connection.execute(
            "INSERT INTO product_groups VALUES(?,?)",
            ("group-1", "PLC"),
        )
        connection.execute(
            "INSERT INTO validation_visible VALUES(?,?)",
            ("version-1", "SOURCE_ORIGINAL"),
        )
        connection.execute(
            "INSERT INTO eligible_anchors VALUES(?,?,?)",
            ("artifact-1", "publication-1", "version-1"),
        )
        connection.execute(
            "INSERT INTO downloadable_versions VALUES(?)",
            ("version-1",),
        )
        connection.execute(
            "INSERT INTO blob_objects VALUES(?,?,?,?)",
            ("blob-1", "a" * 64, 12345, "AVAILABLE"),
        )
        connection.execute(
            "INSERT INTO catalog_quarantine VALUES(?,?,?)",
            ("product", "product-related", None),
        )
        connection.execute(
            "INSERT INTO product_current_selection VALUES(?,?,?)",
            ("product-primary", "version-1", "SELECTED"),
        )
        connection.commit()
    finally:
        connection.close()


class CatalogSnapshotBuilderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.database = self.root / "m1-copy.sqlite"
        create_m1_fixture(self.database)

    def tearDown(self):
        self.temp.cleanup()

    def test_builds_deterministic_shards_and_primary_related_projection(self):
        before = hashlib.sha256(self.database.read_bytes()).hexdigest()
        output = self.root / "snapshot-out"

        report = build_local_snapshot(
            self.database,
            output,
            snapshot_id="snapshot-local-0001",
            generation=1,
            min_client_version="1.0.0.0",
            data_watermark="w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            max_rows=1,
        )

        after = hashlib.sha256(self.database.read_bytes()).hexdigest()
        self.assertEqual(before, after)
        self.assertEqual(report["status"], "BUILT_LOCAL_ONLY")
        self.assertEqual(report["record_count"], 2)
        self.assertEqual(report["shard_count"], 2)
        self.assertEqual(report["historical_key_audit_status"], "MATCH")
        self.assertEqual(report["remote_operations"], [])
        self.assertEqual(report["database_mutations"], [])
        self.assertEqual(report["production_actions"], [])

        manifest_bytes = (output / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        self.assertEqual(
            hashlib.sha256(manifest_bytes).hexdigest(),
            report["manifest_sha256"],
        )
        self.assertEqual(manifest["schema_version"], 3)
        self.assertEqual(manifest["record_count"], 2)
        self.assertEqual(len(manifest["shards"]), 2)

        all_rows = []
        for shard in manifest["shards"]:
            zip_path = output / ("shard-" + str(shard["number"]).zfill(5) + ".zip")
            payload = zip_path.read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), shard["sha256"])
            self.assertEqual(len(payload), shard["size_bytes"])
            self.assertEqual(shard["codec"], "zip-deflate")
            self.assertRegex(shard["payload_ref"], r"^pr1_[A-Za-z0-9_-]{22}$")
            self.assertNotIn("://", shard["payload_ref"])
            with zipfile.ZipFile(zip_path) as archive:
                self.assertEqual(
                    archive.namelist(),
                    ["shard-" + str(shard["number"]).zfill(5) + ".sqlite"],
                )
                raw = archive.read(archive.namelist()[0])
            shard_db = self.root / ("read-" + str(shard["number"]) + ".sqlite")
            shard_db.write_bytes(raw)
            connection = sqlite3.connect(shard_db)
            connection.row_factory = sqlite3.Row
            try:
                rows = connection.execute("SELECT * FROM catalog_records").fetchall()
                self.assertEqual(len(rows), shard["row_count"])
                all_rows.extend(dict(row) for row in rows)
            finally:
                connection.close()

        by_product = {row["product_id"]: row for row in all_rows}
        primary = by_product["product-primary"]
        related = by_product["product-related"]
        self.assertEqual(primary["record_id"], "version-1:product-primary")
        self.assertEqual(primary["filename_key_v1"], "@edz-file:động cơ.edz")
        self.assertEqual(primary["relation_type"], "Primary")
        self.assertEqual(primary["availability"], "Available")
        self.assertEqual(primary["download_capable"], 1)
        self.assertEqual(primary["is_current_selected"], 1)
        self.assertEqual(primary["validation_level"], "SourceOriginal")
        self.assertEqual(related["relation_type"], "Related")
        self.assertEqual(related["is_conflict_hidden"], 1)
        self.assertEqual(related["download_capable"], 0)

    def test_same_source_and_parameters_produce_byte_identical_snapshot(self):
        first = self.root / "snapshot-first"
        second = self.root / "snapshot-second"
        generated_at = datetime(2026, 12, 14, 4, 0, 0, tzinfo=timezone.utc)
        options = dict(
            snapshot_id="snapshot-deterministic-0001",
            generation=7,
            min_client_version="1.0.0.0",
            data_watermark="w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            max_rows=1,
            generated_at=generated_at,
            payload_refs=[
                "pr1_AAAAAAAAAAAAAAAAAAAAAA",
                "pr1_BBBBBBBBBBBBBBBBBBBBBB",
            ],
        )

        build_local_snapshot(self.database, first, **options)
        build_local_snapshot(self.database, second, **options)

        first_manifest = (first / "manifest.json").read_bytes()
        second_manifest = (second / "manifest.json").read_bytes()
        self.assertEqual(first_manifest, second_manifest)

        manifest = json.loads(first_manifest.decode("utf-8"))
        for shard in manifest["shards"]:
            name = "shard-" + str(shard["number"]).zfill(5) + ".zip"
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())

    def test_default_payload_refs_are_random_unique_and_versioned(self):
        output = self.root / "random-payload-refs"
        report = build_local_snapshot(
            self.database,
            output,
            snapshot_id="snapshot-random-refs-0001",
            generation=1,
            min_client_version="1.0.0.0",
            data_watermark="w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            max_rows=1,
        )
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        refs = [shard["payload_ref"] for shard in manifest["shards"]]
        self.assertEqual(report["shard_count"], 2)
        self.assertEqual(len(refs), len(set(refs)))
        self.assertTrue(all(re.fullmatch(r"pr1_[A-Za-z0-9_-]{22}", value) for value in refs))

    def test_invalid_watermark_version_or_length_blocks_build(self):
        invalid_watermarks = [
            "w2_" + ("A" * 43),
            "w1_short",
            "12345678901234567890123456789012345678901234567",
        ]
        for index, watermark in enumerate(invalid_watermarks):
            with self.subTest(watermark=watermark):
                output = self.root / ("invalid-watermark-" + str(index))
                with self.assertRaisesRegex(SnapshotBuildError, "INVALID_OPAQUE_WATERMARK"):
                    build_local_snapshot(
                        self.database,
                        output,
                        snapshot_id="snapshot-invalid-watermark-" + str(index),
                        generation=1,
                        min_client_version="1.0.0.0",
                        data_watermark=watermark,
                        max_rows=1,
                    )
                self.assertFalse(output.exists())

    def test_invalid_duplicate_or_wrong_count_payload_refs_block_build(self):
        invalid_cases = [
            ["not-a-pr1-reference", "pr1_BBBBBBBBBBBBBBBBBBBBBB"],
            ["pr1_AAAAAAAAAAAAAAAAAAAAAA", "pr1_AAAAAAAAAAAAAAAAAAAAAA"],
            ["pr1_AAAAAAAAAAAAAAAAAAAAAA"],
        ]
        for index, payload_refs in enumerate(invalid_cases):
            with self.subTest(payload_refs=payload_refs):
                output = self.root / ("invalid-payload-refs-" + str(index))
                with self.assertRaises(SnapshotBuildError):
                    build_local_snapshot(
                        self.database,
                        output,
                        snapshot_id="snapshot-invalid-refs-" + str(index),
                        generation=1,
                        min_client_version="1.0.0.0",
                        data_watermark="w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                        max_rows=1,
                        payload_refs=payload_refs,
                    )
                self.assertFalse(output.exists())

    def test_mismatched_historical_key_blocks_build_without_output(self):
        connection = sqlite3.connect(self.database)
        connection.execute(
            "UPDATE catalog_artifacts SET filename_key_v1='wrong-key' WHERE catalog_artifact_id='artifact-1'"
        )
        connection.commit()
        connection.close()

        output = self.root / "must-not-exist"
        with self.assertRaisesRegex(SnapshotBuildError, "HISTORICAL_FILENAME_KEY_AUDIT"):
            build_local_snapshot(
                self.database,
                output,
                snapshot_id="snapshot-local-0002",
                generation=1,
                min_client_version="1.0.0.0",
                data_watermark="w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                max_rows=100,
            )
        self.assertFalse(output.exists())

    def test_duplicate_projection_identity_fails_closed(self):
        connection = sqlite3.connect(self.database)
        connection.execute(
            "INSERT INTO artifact_product_links VALUES(?,?,?)",
            ("artifact-1", "product-primary", "RELATED"),
        )
        connection.commit()
        connection.close()

        output = self.root / "duplicate-output"
        with self.assertRaisesRegex(SnapshotBuildError, "DUPLICATE_RECORD_ID"):
            build_local_snapshot(
                self.database,
                output,
                snapshot_id="snapshot-local-0003",
                generation=1,
                min_client_version="1.0.0.0",
                data_watermark="w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                max_rows=100,
            )
        self.assertFalse(output.exists())

    def test_output_directory_must_be_new(self):
        output = self.root / "existing"
        output.mkdir()
        with self.assertRaisesRegex(SnapshotBuildError, "OUTPUT_DIRECTORY_ALREADY_EXISTS"):
            build_local_snapshot(
                self.database,
                output,
                snapshot_id="snapshot-local-0004",
                generation=1,
                min_client_version="1.0.0.0",
                data_watermark="w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                max_rows=100,
            )

    def test_search_normalizer_preserves_filename_identity_distinction(self):
        self.assertEqual(normalize_search_text_v1("ĐỘNG CƠ"), "dong co")
        self.assertEqual(normalize_search_text_v1("Ma\u0301y"), "may")
        self.assertEqual(normalize_search_text_v1("  ABC  "), "  abc  ")


if __name__ == "__main__":
    unittest.main()
