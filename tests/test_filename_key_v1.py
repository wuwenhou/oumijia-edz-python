"""Cross-runtime filename_key_v1 Unicode 15.1 golden-vector tests."""
import hashlib
import json
import pathlib
import sys
import unicodedata
import unittest

from edzbot.filename_key_v1 import (
    CONTRACT,
    search_prefix_to_stored_key_v1,
    stored_key_v1,
    wire_key_v1,
    wire_to_stored_key_v1,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONTRACT_FILE = ROOT / "contracts" / "filename_key_v1_unicode_15_1.json"


class FilenameKeyV1Vectors(unittest.TestCase):
    def test_nfc_runtime_uses_the_contract_unicode_version(self):
        self.assertEqual(CONTRACT["unicode_version"], "15.1.0")
        self.assertEqual(unicodedata.unidata_version, CONTRACT["unicode_version"])

    def test_contract_version_and_frozen_mapping_checksum(self):
        self.assertEqual(CONTRACT["unicode_version"], "15.1.0")
        actual = hashlib.sha256(CONTRACT["lowercase_ranges"].encode("ascii")).hexdigest()
        self.assertEqual(actual, CONTRACT["lowercase_ranges_sha256"])

    def test_all_shared_wire_and_storage_vectors(self):
        for vector in CONTRACT["vectors"]:
            with self.subTest(input=vector["input"]):
                self.assertEqual(wire_key_v1(vector["input"]), vector["wire_key"])
                self.assertEqual(stored_key_v1(vector["input"]), vector["stored_key"])

    def test_frozen_lowercase_table_matches_cpython_unicode_15_1_exhaustively(self):
        self.assertEqual(sys.version_info[:2], (3, 13))
        self.assertEqual(unicodedata.unidata_version, "15.1.0")

        mappings = []
        for code_point in range(sys.maxunicode + 1):
            lowered = chr(code_point).lower()
            if len(lowered) == 1 and ord(lowered) != code_point:
                mappings.append((code_point, ord(lowered) - code_point))

        ranges = []
        start = previous = None
        offset = None
        for code_point, current_offset in mappings:
            if start is not None and code_point == previous + 1 and current_offset == offset:
                previous = code_point
                continue
            if start is not None:
                ranges.append((start, previous, offset))
            start = previous = code_point
            offset = current_offset
        if start is not None:
            ranges.append((start, previous, offset))

        encoded = ",".join(
            f"{first:X}-{last:X}:{'+' if delta >= 0 else '-'}{abs(delta):X}"
            for first, last, delta in ranges
        )
        self.assertEqual(encoded, CONTRACT["lowercase_ranges"])
        self.assertEqual(
            hashlib.sha256(encoded.encode("ascii")).hexdigest(),
            CONTRACT["lowercase_ranges_sha256"],
        )

    def test_wire_and_query_prefix_conversion(self):
        self.assertEqual(wire_to_stored_key_v1("@edz-file:part.edz"), "part.edz")
        self.assertEqual(search_prefix_to_stored_key_v1("Part"), "part")
        self.assertEqual(search_prefix_to_stored_key_v1("@edz-file:ĐỘNG"), "động")
        self.assertEqual(search_prefix_to_stored_key_v1("Ma\u0301y"), "máy")

    def test_rejects_bad_inputs(self):
        for value in ("", "dir/part.edz"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    search_prefix_to_stored_key_v1(value)
        with self.assertRaises(ValueError):
            wire_to_stored_key_v1("part.edz")
        with self.assertRaises(ValueError):
            wire_to_stored_key_v1("@edz-file:dir/part.edz")


if __name__ == "__main__":
    unittest.main()
