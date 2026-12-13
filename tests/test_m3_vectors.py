"""Shared cross-language M3 vectors, consumed directly from the shared file.

The Python side must read contracts/m3/m3_cross_language_vectors.v1.json
itself (the same file mirrored in the Windows/Cloudflare repositories) instead
of maintaining a private fixture.
"""
import hashlib
import hmac
import json
import pathlib
import unittest

from edzbot.license import keys
from edzbot.license.http_api import canonical_signature_input
from edzbot.sync_agent.outbox import CatalogEvent

ROOT = pathlib.Path(__file__).resolve().parents[1]
VECTORS = ROOT / "contracts" / "m3" / "m3_cross_language_vectors.v1.json"


class SharedVectors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(VECTORS.read_text(encoding="utf-8"))

    def test_file_is_shared_and_synthetic(self):
        self.assertEqual(self.data["schema_version"], 1)
        self.assertIn("NOT_FROZEN", self.data["status"])
        self.assertIn("Never configure", self.data["notice"])

    def test_session_payload_encoding(self):
        v = self.data["session_token"]
        self.assertEqual(keys._b64url(v["payload_json_utf8"].encode("utf-8")),
                         v["payload_base64url_no_padding"])

    def test_session_signing_input_and_signature(self):
        v = self.data["session_token"]
        secret = v["test_key_utf8"].encode()
        signing_input = ("oumj1." + v["payload_base64url_no_padding"]).encode("ascii")
        self.assertEqual(signing_input.decode("ascii"), v["signing_input_ascii"])
        signature = keys._b64url(hmac.new(secret, signing_input, hashlib.sha256).digest())
        self.assertEqual(signature, v["signature_base64url_no_padding"])
        self.assertEqual(f"oumj1.{v['payload_base64url_no_padding']}.{signature}", v["token"])

    def test_session_verify(self):
        v = self.data["session_token"]
        claims = keys.verify_session_token({"vector-kid-01": v["test_key_utf8"].encode()},
                                           v["token"], audience="edz-catalog", now=1800000100)
        self.assertEqual(claims, json.loads(v["payload_json_utf8"]))

    def test_internal_hmac_canonical_input(self):
        v = self.data["internal_request_hmac"]
        body = v["body_utf8"].encode()
        self.assertEqual(hashlib.sha256(body).hexdigest(), v["body_sha256_hex"])
        canonical = canonical_signature_input(v["method"], v["raw_path_and_query"],
                                              int(v["timestamp_ascii"]), v["nonce_ascii"], body)
        self.assertEqual(canonical.decode(), v["canonical_input_utf8"])
        signature = hmac.new(v["test_key_utf8"].encode(), canonical, hashlib.sha256).hexdigest()
        self.assertEqual(signature, v["signature_hex"])
        self.assertFalse(canonical.endswith(b"\n"))

    def test_query_mutation_changes_signature(self):
        v = self.data["internal_request_hmac"]
        body = v["body_utf8"].encode()

        def sign(path):
            return hmac.new(v["test_key_utf8"].encode(),
                            canonical_signature_input(v["method"], path, int(v["timestamp_ascii"]),
                                                      v["nonce_ascii"], body),
                            hashlib.sha256).hexdigest()

        baseline = sign(v["raw_path_and_query"])
        mutations = [
            "/internal/v1/catalog/events?batch=2&cursor=a%2Fb",   # value changed
            "/internal/v1/catalog/events?cursor=a%2Fb&batch=1",   # query reordered
            "/internal/v1/catalog/events?batch=1&cursor=a/b",     # percent-decoded
            "/internal/v1/catalog/events?batch=1&cursor=a%252Fb", # double-encoded
        ]
        for path in mutations:
            with self.subTest(path=path):
                self.assertNotEqual(sign(path), baseline)

    def test_catalog_event_v2_identity(self):
        v = self.data["catalog_event_v2"]
        event = CatalogEvent(v["entity_type"], v["entity_id"], v["entity_revision"],
                             v["operation"], v["payload"])
        self.assertEqual(event.payload_json, v["payload_json_utf8"])
        self.assertEqual(len(event.payload_bytes), v["payload_bytes"])
        self.assertEqual(hashlib.sha256(event.payload_bytes).hexdigest(), v["payload_sha256_hex"])
        tuple_bytes = b"".join(
            len(field.encode("utf-8")).to_bytes(4, "big") + field.encode("utf-8")
            for field in v["identity_tuple_fields"]
        )
        self.assertEqual(tuple_bytes.hex(), v["identity_tuple_bytes_hex"])
        self.assertEqual("ev2_" + hashlib.sha256(tuple_bytes).hexdigest(), v["event_id"])
        self.assertEqual(event.event_id, v["event_id"])

    def test_method_is_uppercased(self):
        v = self.data["internal_request_hmac"]
        body = v["body_utf8"].encode()
        upper = canonical_signature_input(v["method"], v["raw_path_and_query"],
                                          int(v["timestamp_ascii"]), v["nonce_ascii"], body)
        lower = canonical_signature_input(v["method"].lower(), v["raw_path_and_query"],
                                          int(v["timestamp_ascii"]), v["nonce_ascii"], body)
        self.assertEqual(upper, lower)  # the canonicalizer uppercases the method


if __name__ == "__main__":
    unittest.main()
