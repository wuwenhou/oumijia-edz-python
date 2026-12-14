"""Cross-runtime filename_key_v1 Unicode 15.1 golden-vector tests."""
import hashlib
import json
import pathlib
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
    def test_contract_version_and_frozen_mapping_checksum(self):
        self.assertEqual(CONTRACT["unicode_version"], "15.1.0")
        actual = hashlib.sha256(CONTRACT["lowercase_ranges"].encode("ascii")).hexdigest()
        self.assertEqual(actual, CONTRACT["lowercase_ranges_sha256"])

    def test_all_shared_wire_and_storage_vectors(self):
        for vector in CONTRACT["vectors"]:
            with self.subTest(input=vector["input"]):
                self.assertEqual(wire_key_v1(vector["input"]), vector["wire_key"])
                self.assertEqual(stored_key_v1(vector["input"]), vector["stored_key"])

    def test_wire_and_query_prefix_conversion(self):
        self.assertEqual(wire_to_stored_key_v1("@edz-file:part.edz"), "part.edz")
        self.assertEqual(search_prefix_to_stored_key_v1("Part"), "part")
        self.assertEqual(search_prefix_to_stored_key_v1("@edz-file:ĐỘNG"), "động")
        self.assertEqual(search_prefix_to_stored_key_v1("Ma\\u0301y"), "máy")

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
