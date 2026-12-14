"""Read-only historical filename-key audit tests."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from edzbot.filename_key_audit import (
    FilenameKeyAuditError,
    audit_database,
    main,
)
from edzbot.filename_key_v1 import stored_key_v1, wire_key_v1


def create_database(path: Path, rows: list[tuple[str, str, str]]) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            CREATE TABLE catalog_artifacts (
                catalog_artifact_id TEXT PRIMARY KEY,
                filename_original TEXT NOT NULL,
                filename_key_v1 TEXT NOT NULL
            )
            """
        )
        connection.executemany(
            "INSERT INTO catalog_artifacts VALUES(?,?,?)",
            rows,
        )
        connection.commit()
    finally:
        connection.close()


class FilenameKeyAuditTests(unittest.TestCase):
    def test_all_matching_rows_returns_match_and_no_actions(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "catalog.sqlite"
            rows = [
                ("a1", "ĐỘNG CƠ.EDZ", stored_key_v1("ĐỘNG CƠ.EDZ")),
                ("a2", r"C:\\edz\\Part.edz", stored_key_v1(r"C:\\edz\\Part.edz")),
            ]
            create_database(db, rows)

            report = audit_database(db)
            self.assertEqual(report["status"], "MATCH")
            self.assertTrue(report["read_only"])
            self.assertEqual(report["total_rows"], 2)
            self.assertEqual(report["matched_rows"], 2)
            self.assertEqual(report["mismatched_rows"], 0)
            self.assertEqual(report["actions_taken"], [])
            self.assertEqual(report["key_contract"]["unicode_version"], "15.1.0")

    def test_classifies_known_legacy_forms_without_rewriting(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "legacy.sqlite"
            py_filename = r"C:\\EDZ\\İstanbul.edz"
            ascii_filename = r"C:\\EDZ\\ĐỘNG CƠ.EDZ"
            wire_filename = "Part.edz"
            py_legacy = "İstanbul.edz".lower()
            ascii_legacy = "ĐỘNG CƠ.EDZ".translate(str.maketrans(
                "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
            ))
            rows = [
                ("a1", py_filename, py_legacy),
                ("a2", ascii_filename, ascii_legacy),
                ("a3", wire_filename, wire_key_v1(wire_filename)),
                ("a4", "other.edz", "some-other-key"),
            ]
            create_database(db, rows)
            before = hashlib.sha256(db.read_bytes()).hexdigest()

            report = audit_database(db, max_samples=10)

            after = hashlib.sha256(db.read_bytes()).hexdigest()
            self.assertEqual(before, after)
            self.assertEqual(report["status"], "REQUIRES_REVIEW")
            self.assertEqual(report["matched_rows"], 0)
            self.assertEqual(report["mismatched_rows"], 4)
            self.assertEqual(
                report["mismatch_reasons"],
                {
                    "KEY_MISMATCH": 1,
                    "PYTHON_FULL_LOWER_LEGACY": 1,
                    "SQLITE_ASCII_LOWER_LEGACY": 1,
                    "STORED_WITH_WIRE_SENTINEL": 1,
                },
            )
            self.assertEqual(report["actions_taken"], [])

    def test_mismatch_samples_are_bounded_and_digest_is_deterministic(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "many.sqlite"
            rows = [(f"id-{i:03}", f"File-{i}.edz", "wrong") for i in range(12)]
            create_database(db, rows)

            first = audit_database(db, max_samples=3)
            second = audit_database(db, max_samples=3)
            self.assertEqual(len(first["samples"]), 3)
            self.assertEqual(first["audit_digest_sha256"], second["audit_digest_sha256"])
            self.assertEqual(first["audit_digest_sha256"], first["audit_digest_sha256"].lower())

    def test_empty_table_is_not_reported_as_a_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "empty.sqlite"
            create_database(db, [])
            report = audit_database(db)
            self.assertEqual(report["status"], "EMPTY_CATALOG")
            self.assertEqual(report["matched_rows"], 0)

    def test_missing_table_or_columns_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "wrong-schema.sqlite"
            connection = sqlite3.connect(db)
            connection.execute("CREATE TABLE other_table(id TEXT)")
            connection.commit()
            connection.close()
            with self.assertRaises(FilenameKeyAuditError):
                audit_database(db)

    def test_read_only_connection_rejects_any_write(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "readonly.sqlite"
            create_database(db, [("a1", "Part.edz", stored_key_v1("Part.edz"))])
            uri = db.resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True)
            connection.execute("PRAGMA query_only=ON")
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute(
                    "UPDATE catalog_artifacts SET filename_key_v1='changed' WHERE catalog_artifact_id='a1'"
                )
            connection.close()

    def test_malformed_sqlite_blob_values_are_reported_not_crashing_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "blob.sqlite"
            connection = sqlite3.connect(db)
            connection.execute(
                "CREATE TABLE catalog_artifacts (catalog_artifact_id, filename_original, filename_key_v1)"
            )
            connection.execute(
                "INSERT INTO catalog_artifacts VALUES(?,?,?)",
                ("blob-row", sqlite3.Binary(b"\\xff"), sqlite3.Binary(b"\\x00")),
            )
            connection.commit()
            connection.close()

            report = audit_database(db)
            self.assertEqual(report["status"], "REQUIRES_REVIEW")
            self.assertEqual(report["invalid_rows"], 1)
            self.assertEqual(report["mismatch_reasons"], {"INVALID_FILENAME_ORIGINAL": 1})
            self.assertRegex(report["audit_digest_sha256"], r"^[0-9a-f]{64}$")

    def test_cli_exits_nonzero_when_any_mismatch_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "mismatch.sqlite"
            create_database(db, [("a1", "Part.edz", "wrong")])
            self.assertEqual(main(["--database", str(db)]), 2)


if __name__ == "__main__":
    unittest.main()
