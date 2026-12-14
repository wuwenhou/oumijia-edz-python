"""Cross-workstream schema-v3 exact-byte snapshot manifest golden vector."""
from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path


GOLDEN_SHA256 = "95534e6dd7636f01c2c3774498083693d7a6b73c116e75c048b05daf8ef49ada"
EXPECTED_ROOT_KEYS = [
    "schema_version",
    "contract_version",
    "snapshot_id",
    "generation",
    "generated_at_utc",
    "record_count",
    "total_bytes",
    "previous_snapshot_id",
    "min_client_version",
    "data_watermark",
    "shards",
]
EXPECTED_SHARD_KEYS = [
    "number",
    "sha256",
    "size_bytes",
    "row_count",
    "codec",
    "payload_ref",
]


class SnapshotWireGoldenTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(__file__).resolve().parents[1] / "contracts" / "snapshot_wire_v3_golden.json"
        self.raw = self.path.read_bytes()

    def test_exact_utf8_bytes_and_external_sha256(self):
        self.assertFalse(self.raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(hashlib.sha256(self.raw).hexdigest(), GOLDEN_SHA256)
        source = self.raw.decode("utf-8", errors="strict")
        value = json.loads(source)
        self.assertEqual(
            json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            self.raw,
        )

    def test_fixed_root_and_shard_property_order_and_pr1_reference(self):
        source = self.raw.decode("utf-8")
        value = json.loads(source, object_pairs_hook=lambda pairs: pairs)
        root_keys = [key for key, _ in value]
        self.assertEqual(root_keys, EXPECTED_ROOT_KEYS)
        value_map = dict(value)
        self.assertEqual(value_map["schema_version"], 3)
        self.assertEqual(value_map["record_count"], 1)
        self.assertEqual(value_map["total_bytes"], 123)
        self.assertEqual(value_map["generation"], 12)
        self.assertTrue(value_map["data_watermark"].startswith("w1_"))
        self.assertRegex(value_map["data_watermark"], r"^w1_[A-Za-z0-9_-]{43}$")

        shards = value_map["shards"]
        self.assertEqual(len(shards), 1)
        self.assertEqual([key for key, _ in shards[0]], EXPECTED_SHARD_KEYS)
        shard = dict(shards[0])
        self.assertEqual(shard["codec"], "zip-deflate")
        self.assertRegex(shard["payload_ref"], r"^pr1_[A-Za-z0-9_-]{22}$")


if __name__ == "__main__":
    unittest.main()
