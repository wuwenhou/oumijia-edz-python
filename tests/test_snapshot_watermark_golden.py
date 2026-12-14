"""Cross-language HMAC watermark v1 known-answer test vector."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import unittest
from pathlib import Path


class SnapshotWatermarkGoldenTests(unittest.TestCase):
    def test_hmac_watermark_matches_shared_known_answer_vector(self):
        fixture_path = Path(__file__).resolve().parents[1] / "contracts" / "snapshot_watermark_v1_golden.json"
        vector = json.loads(fixture_path.read_text(encoding="utf-8"))
        key = bytes.fromhex(vector["test_key_hex"])
        message = (
            b"oumijia.snapshot-watermark.v1\0"
            + vector["snapshot_id"].encode("utf-8")
            + b"\0"
            + str(vector["data_watermark_seq"]).encode("ascii")
        )
        digest = hmac.new(key, message, hashlib.sha256).digest()
        token = "w1_" + base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")

        self.assertEqual(token, vector["token"])
        self.assertRegex(token, r"^w1_[A-Za-z0-9_-]{43}$")


if __name__ == "__main__":
    unittest.main()
