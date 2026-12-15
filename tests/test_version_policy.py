"""Shared cross-platform version policy tests (Python/SQLite prototype only).

These tests exercise the Backend reference parser against the shared fixture
that the Windows client must mirror byte-for-byte. They are not Cloudflare D1
evidence and do not authorize any client/backend HTTP integration.
"""
import json
import pathlib
import unittest

from edzbot import version_policy as vp

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "catalog_client_version_fixtures.v1.json"
MATRIX = ROOT / "docs" / "proposals" / "d1-r2-v0.3" / "version_policy" / "SUPPORTED_CLIENT_MATRIX_v1.json"


class FixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = FIXTURE.read_bytes()
        cls.data = json.loads(cls.raw.decode("utf-8"))

    def test_fixture_bytes(self):
        self.assertFalse(self.raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM not allowed")
        self.assertNotIn(b"\r", self.raw, "LF line endings only")
        self.assertTrue(self.raw.endswith(b"\n"), "one trailing newline required")
        self.assertFalse(self.raw.endswith(b"\n\n"), "exactly one trailing newline")
        self.assertEqual(self.data["component_max"], vp.COMPONENT_MAX)
        self.assertEqual(self.data["component_count"], vp.COMPONENT_COUNT)

    def test_valid(self):
        for case in self.data["valid"]:
            with self.subTest(id=case["id"]):
                self.assertEqual(vp.parse_client_version(case["value"]), tuple(case["components"]))

    def test_invalid(self):
        for case in self.data["invalid"]:
            with self.subTest(id=case["id"]):
                with self.assertRaises(vp.ClientVersionError) as ctx:
                    vp.parse_client_version(case["value"])
                self.assertEqual(ctx.exception.code, case["reason"])

    def test_comparisons(self):
        for case in self.data["comparisons"]:
            with self.subTest(id=case["id"]):
                self.assertEqual(vp.compare_versions(case["left"], case["right"]), case["expected_order"])

    def test_oversized_component_is_overflow(self):
        huge = "1" + "0" * 5000
        for value in (huge + ".0.0.0", "0." + huge + ".0.0", "0.0." + huge + ".0", "0.0.0." + huge):
            with self.subTest(value=value[:12]):
                with self.assertRaises(vp.ClientVersionError) as ctx:
                    vp.parse_client_version(value)
                self.assertEqual(ctx.exception.code, "COMPONENT_OVERFLOW")
        self.assertEqual(vp.parse_client_version("2147483647.0.0.0"), (2147483647, 0, 0, 0))


class MatrixTests(unittest.TestCase):
    @staticmethod
    def matrix(entries, status="APPROVED"):
        return {"status": status, "default_action": "DENY", "active_supported_clients": entries}

    @staticmethod
    def entry(lo, hi, schema=3, status="ACTIVE"):
        return {"min_version": lo, "max_version": hi, "catalog_schema_version": schema, "status": status}

    def test_default_deny(self):
        self.assertEqual(vp.client_support("0.8.0.8", "0.8.0.8", 3, self.matrix([])),
                         "CLIENT_VERSION_UNSUPPORTED")

    def test_supported_same_major_schema(self):
        m = self.matrix([self.entry("0.8.0.0", "1.0.0.0")])
        self.assertEqual(vp.client_support("0.9.0.0", "0.8.0.8", 3, m), "OK")

    def test_below_minimum(self):
        m = self.matrix([self.entry("0.8.0.0", "1.0.0.0")])
        self.assertEqual(vp.client_support("0.7.9.9", "0.8.0.8", 3, m), "CLIENT_VERSION_TOO_OLD")

    def test_unsupported_major(self):
        m = self.matrix([self.entry("0.8.0.0", "1.0.0.0")])
        self.assertEqual(vp.client_support("2.0.0.0", "0.8.0.8", 3, m), "CLIENT_VERSION_UNSUPPORTED")

    def test_unsupported_schema(self):
        m = self.matrix([self.entry("0.8.0.0", "1.0.0.0", schema=4)])
        self.assertEqual(vp.client_support("0.9.0.0", "0.8.0.8", 3, m), "CLIENT_VERSION_UNSUPPORTED")

    def test_outside_explicit_range(self):
        m = self.matrix([self.entry("0.8.0.0", "0.9.0.0")])
        self.assertEqual(vp.client_support("0.9.0.0", "0.8.0.8", 3, m), "CLIENT_VERSION_UNSUPPORTED")

    def test_inactive_entry_ignored(self):
        m = self.matrix([self.entry("0.8.0.0", "1.0.0.0", status="DRAFT")])
        self.assertEqual(vp.client_support("0.9.0.0", "0.8.0.8", 3, m), "CLIENT_VERSION_UNSUPPORTED")

    def test_draft_matrix_never_authorizes(self):
        m = self.matrix([self.entry("0.8.0.0", "1.0.0.0")], status="DRAFT")
        self.assertEqual(vp.client_support("0.9.0.0", "0.8.0.8", 3, m), "CLIENT_VERSION_UNSUPPORTED")

    def test_repository_matrix_is_draft_and_empty(self):
        raw = json.loads(MATRIX.read_text(encoding="utf-8"))
        self.assertEqual(raw["status"], "DRAFT")
        self.assertEqual(raw["default_action"], "DENY")
        self.assertEqual(raw["active_supported_clients"], [])
        self.assertTrue(raw["owner_approval"]["required"])
        vp.load_support_matrix(MATRIX)


if __name__ == "__main__":
    unittest.main()
