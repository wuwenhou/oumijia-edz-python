"""Device-key outbox + HMAC sender tests (SQLite/mock Worker prototype)."""
import hashlib
import json
import pathlib
import tempfile
import unittest

from edzbot.license.device_key_outbox import (DeviceKeyEvent, DeviceKeyOutbox, MockWorker, OutboxError,
                                             TransientError, WorkerHMACSigner, canonical_json, hmac_canonical_input)

PUB1 = "a" * 64
PUB2 = "b" * 64
SECRET = b"device-key-test-secret-32-bytes!!"


class Clock:
    def __init__(self):
        self.now = 1_900_000_000.0

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "dk.db"
        self.clock = Clock()
        self.worker = MockWorker({"k1": SECRET}, clock=self.clock)
        self.signer = WorkerHMACSigner({"k1": SECRET}, "k1", clock=self.clock)
        self.outbox = DeviceKeyOutbox(self.path, self.worker.handle, self.signer, clock=self.clock)

    def tearDown(self):
        self.outbox.close()
        self._tmp.cleanup()


class OutboxTests(Base):
    def event(self, revision=1, pub=PUB1, device="dev-hash-01", action="ENROLL"):
        return DeviceKeyEvent(device, action, pub, revision)

    def test_enqueue_idempotent_and_revision_conflict(self):
        self.assertTrue(self.outbox.enqueue(self.event()))
        self.assertFalse(self.outbox.enqueue(self.event()))
        with self.assertRaises(OutboxError) as ctx:
            self.outbox.enqueue(self.event(pub=PUB2))
        self.assertEqual(ctx.exception.code, "REVISION_CONFLICT")

    def test_dispatch_ack_and_sync(self):
        self.outbox.enqueue(self.event())
        summary = self.outbox.dispatch_once()
        self.assertEqual(summary["acked"], 1)
        self.assertEqual(self.outbox.checkpoint(), 1)
        synced = self.outbox.synced_key("dev-hash-01")
        self.assertTrue(synced["worker_key_id"].startswith("wk_"))
        self.assertEqual(synced["synced_revision"], 1)

    def test_duplicate_ack_is_not_reapplied(self):
        self.outbox.enqueue(self.event())
        self.outbox.dispatch_once()
        first = self.outbox.synced_key("dev-hash-01")["worker_key_id"]
        # Re-sign the same event under a new revision row is a conflict, so replay the ACK path
        # by forcing the row back to PENDING (server still has the event -> DUPLICATE).
        self.outbox.db.execute("UPDATE device_key_outbox SET state='PENDING'")
        summary = self.outbox.dispatch_once()
        self.assertEqual(summary["duplicate"], 1)
        self.assertEqual(self.worker.keys["dev-hash-01"]["key_id"], first)

    def test_conflict_marks_failed(self):
        self.outbox.enqueue(self.event())
        self.worker.conflict_events.add(self.event().event_id)
        summary = self.outbox.dispatch_once()
        self.assertEqual(summary["conflict"], 1)
        self.assertEqual(self.outbox.counts(), {"FAILED": 1})
        self.assertEqual(self.outbox.checkpoint(), 0)

    def test_transient_retry_then_success(self):
        calls = {"n": 0}
        real = self.worker.handle

        def flaky(headers, path, body):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TransientError("503")
            return real(headers, path, body)
        self.outbox.transport = flaky
        self.outbox.enqueue(self.event())
        self.assertEqual(self.outbox.dispatch_once()["retry"], 1)
        self.clock.now += 3601
        self.assertEqual(self.outbox.dispatch_once()["acked"], 1)

    def test_nonce_replay_rejected(self):
        body = canonical_json({"events": []}).encode()
        headers = self.signer.sign("POST", "/internal/v1/device-keys/events", body)
        self.worker.handle(headers, "/internal/v1/device-keys/events", body)
        with self.assertRaises(Exception) as ctx:
            self.worker.handle(headers, "/internal/v1/device-keys/events", body)
        self.assertEqual(str(ctx.exception), "UNAUTHORIZED_REPLAY")

    def test_stale_timestamp_rejected(self):
        body = canonical_json({"events": []}).encode()
        headers = self.signer.sign("POST", "/internal/v1/device-keys/events", body, timestamp=int(self.clock()) - 1000)
        with self.assertRaises(Exception) as ctx:
            self.worker.handle(headers, "/internal/v1/device-keys/events", body)
        self.assertEqual(str(ctx.exception), "UNAUTHORIZED_STALE")

    def test_kid_rotation_overlap(self):
        old_secret = b"old-device-key-secret-32-bytes!"
        self.worker.secrets["k0"] = old_secret
        old_signer = WorkerHMACSigner({"k0": old_secret}, "k0", clock=self.clock)
        body = canonical_json({"events": []}).encode()
        headers = old_signer.sign("POST", "/internal/v1/device-keys/events", body)
        self.assertEqual(headers["X-OUMIJIA-Kid"], "k0")
        self.worker.handle(headers, "/internal/v1/device-keys/events", body)  # old kid accepted during overlap
        self.assertEqual(self.signer.sign("POST", "/internal/v1/device-keys/events", body)["X-OUMIJIA-Kid"], "k1")

    def test_restart_resumes(self):
        self.outbox.enqueue(self.event())
        self.outbox.close()
        self.outbox = DeviceKeyOutbox(self.path, self.worker.handle, self.signer, clock=self.clock)
        self.assertEqual(self.outbox.counts(), {"PENDING": 1})
        self.outbox.dispatch_once()
        self.assertEqual(self.outbox.checkpoint(), 1)


class SharedVector(unittest.TestCase):
    def test_hmac_golden_vector(self):
        vector = json.loads((pathlib.Path(__file__).resolve().parents[1] / "contracts" / "m3" /
                             "device_key_outbox_hmac_v1.json").read_text(encoding="utf-8"))
        body = vector["body_utf8"].encode("utf-8")
        self.assertEqual(hashlib.sha256(body).hexdigest(), vector["body_sha256_hex"])
        canonical = hmac_canonical_input(vector["method"], vector["path"], vector["timestamp"], vector["nonce"], body)
        self.assertEqual(canonical.decode("utf-8"), vector["canonical_input_utf8"])
        signature = __import__("hmac").new(bytes.fromhex(vector["test_key_hex"]), canonical, hashlib.sha256).hexdigest()
        self.assertEqual(signature, vector["signature_hex"])


if __name__ == "__main__":
    unittest.main()
