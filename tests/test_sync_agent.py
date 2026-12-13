"""Telegram Sync Agent outbox + transfer adapter prototype tests (local only)."""
import pathlib
import tempfile
import time
import unittest

from edzbot.sync_agent.outbox import (MAX_SAFE_JSON_INTEGER, CatalogEvent, EventConflict, MockIngestionClient,
                                     Outbox, PermanentError, SourceUnavailable, reconcile_source)
from edzbot.sync_agent.transfer import MockTransferAdapter, TransferError

SHA = "a" * 64


class FakeClock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class OutboxBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "outbox.db"
        self.clock = FakeClock()
        self.client = MockIngestionClient()
        self.outbox = Outbox(self.path, self.client, base_delay=5.0, max_attempts=3, clock=self.clock)

    def tearDown(self):
        self.outbox.close()
        self._tmp.cleanup()

    def event(self, revision=1, entity="a1"):
        return CatalogEvent("catalog_artifact", entity, revision, "UPSERT", {"name": "x.edz"})


class OutboxTests(OutboxBase):
    def test_enqueue_idempotent(self):
        self.assertTrue(self.outbox.enqueue(self.event()))
        self.assertFalse(self.outbox.enqueue(self.event()))
        self.assertEqual(self.outbox.counts(), {"PENDING": 1})

    def test_dispatch_and_checkpoint(self):
        for i in range(3):
            self.outbox.enqueue(self.event(revision=i + 1))
        summary = self.outbox.dispatch_once()
        self.assertEqual(summary["sent"], 3)
        self.assertEqual(self.outbox.checkpoint(), 3)
        self.assertEqual(len(self.client.applied), 3)

    def test_bounded_retry_then_failed(self):
        self.client.transient_failures = 10
        self.outbox.enqueue(self.event())
        for _ in range(3):
            self.outbox.dispatch_once()
            self.clock.now += 3601
        self.assertEqual(self.outbox.counts(), {"FAILED": 1})
        self.assertEqual(self.outbox.checkpoint(), 0)

    def test_checkpoint_is_contiguous_prefix(self):
        self.outbox.enqueue(self.event(revision=1))
        second = self.event(revision=2)
        self.outbox.enqueue(second)
        # Make the first event fail permanently, the second one succeeds.
        original = self.client.send_events
        calls = {"n": 0}

        def flaky(events):
            calls["n"] += 1
            if events[0].entity_revision == 1:
                raise PermanentError("bad")
            return original(events)
        self.client.send_events = flaky
        self.outbox.dispatch_once()
        self.assertEqual(self.outbox.checkpoint(), 0)

    def test_ambiguous_send_retried_with_same_identity(self):
        self.client.apply_then_raise = 1
        self.outbox.enqueue(self.event())
        self.outbox.dispatch_once()          # server applied, client saw timeout
        self.clock.now += 3601
        self.outbox.dispatch_once()          # same event id resent
        self.assertEqual(len(self.client.applied), 1)
        self.assertEqual(self.client.duplicates, 1)
        self.assertEqual(self.outbox.counts(), {"SENT": 1})
        self.assertEqual(self.outbox.checkpoint(), 1)

    def test_crash_restart_resumes(self):
        self.outbox.enqueue(self.event())
        self.outbox.close()
        self.outbox = Outbox(self.path, self.client, clock=self.clock)
        self.assertEqual(self.outbox.counts(), {"PENDING": 1})
        self.outbox.dispatch_once()
        self.assertEqual(self.outbox.checkpoint(), 1)

    def test_permanent_failure(self):
        self.client.permanent = True
        self.outbox.enqueue(self.event())
        self.outbox.dispatch_once()
        self.assertEqual(self.outbox.counts(), {"FAILED": 1})

    def test_event_identity_includes_operation(self):
        up = CatalogEvent("catalog_artifact", "a1", 1, "UPSERT", {"x": 1})
        tomb = CatalogEvent("catalog_artifact", "a1", 1, "TOMBSTONE", {"x": 1})
        self.assertNotEqual(up.event_id, tomb.event_id)
        self.outbox.enqueue(up)
        with self.assertRaises(EventConflict):
            self.outbox.enqueue(tomb)

    def test_event_canonical_unicode_and_numbers(self):
        event = CatalogEvent("catalog_artifact", "a1", 1, "UPSERT", {"title": "Máy khởi động", "n": 10})
        self.assertEqual(event.payload_json, '{"n":10,"title":"Máy khởi động"}')
        with self.assertRaises(ValueError):
            CatalogEvent("catalog_artifact", "a1", 1, "UPSERT", {"n": 1.5})

    def test_entity_revision_requires_positive_safe_integer(self):
        for revision in (0, -1, 1.5, "1", True, MAX_SAFE_JSON_INTEGER + 1):
            with self.subTest(revision=revision):
                with self.assertRaises(ValueError):
                    CatalogEvent("catalog_artifact", "a1", revision, "UPSERT", {"name": "x.edz"})

    def test_event_payload_requires_json_object_and_safe_json_values(self):
        invalid_payloads = (
            None,
            [1, 2],
            {"n": 1.5},
            {"n": MAX_SAFE_JSON_INTEGER + 1},
            {1: "non-string object key"},
            {"Tên": "non-ASCII property name"},
            {"nested": (1, 2)},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    CatalogEvent("catalog_artifact", "a1", 1, "UPSERT", payload)

        accepted = CatalogEvent("catalog_artifact", "a1", 1, "UPSERT",
                                {"enabled": True, "optional": None, "size": MAX_SAFE_JSON_INTEGER})
        self.assertIn('"enabled":true', accepted.payload_json)
        self.assertIn('"optional":null', accepted.payload_json)

    def test_reconcile_rejects_noncanonical_sha_and_unsafe_size(self):
        for item in (
            {"sha256": "A" * 64, "size": 100},
            {"sha256": SHA, "size": 1.5},
            {"sha256": SHA, "size": True},
            {"sha256": SHA, "size": MAX_SAFE_JSON_INTEGER + 1},
        ):
            with self.subTest(item=item):
                with self.assertRaises(SourceUnavailable):
                    reconcile_source(SourceReader(item), "-100", 1, 0)

    def test_barrier_503_keeps_pending_and_checkpoint(self):
        self.client.barrier_times = 1
        self.client.retry_after = 30
        self.outbox.enqueue(self.event())
        summary = self.outbox.dispatch_once()
        self.assertEqual(summary["barrier"], 1)
        self.assertEqual(self.outbox.counts(), {"PENDING": 1})
        self.assertEqual(self.outbox.checkpoint(), 0)
        row = self.outbox.db.execute("SELECT next_attempt_at,last_error,attempts FROM outbox_events").fetchone()
        self.assertEqual(row["last_error"], "SNAPSHOT_BUILD_IN_PROGRESS")
        self.assertEqual(row["attempts"], 0)
        self.assertEqual(row["next_attempt_at"], self.clock.now + 30)
        self.clock.now += 31
        self.outbox.dispatch_once()
        self.assertEqual(self.outbox.checkpoint(), 1)
        self.assertEqual(len(self.client.applied), 1)


class SourceReader:
    def __init__(self, result):
        self.result = result

    def fetch(self, chat_ref, message_ref, part_index):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class ReconcileTests(unittest.TestCase):
    def test_source_access_failure(self):
        with self.assertRaises(SourceUnavailable):
            reconcile_source(SourceReader(OSError("denied")), "-100", 1, 0)

    def test_missing_file(self):
        event = reconcile_source(SourceReader(None), "-100", 1, 0)
        self.assertEqual(event.payload_json.count("UNAVAILABLE"), 1)
        self.assertNotIn("sha256", event.payload_json)

    def test_verified_sha_and_size(self):
        event = reconcile_source(SourceReader({"sha256": SHA, "size": 1234, "part_key": "SIE.1"}),
                                 "-100", 1, 0)
        self.assertIn(SHA, event.payload_json)
        self.assertIn("AVAILABLE", event.payload_json)

    def test_unverified_identity(self):
        with self.assertRaises(SourceUnavailable):
            reconcile_source(SourceReader({"sha256": "short", "size": 1}), "-100", 1, 0)


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.bytes = b"hello-edz" * 10
        import hashlib
        self.sha = hashlib.sha256(self.bytes).hexdigest()
        self.adapter = MockTransferAdapter([{"job_id": "j1", "job_handle": "h-opaque-1",
                                             "upload_authorization": "scoped-auth-1",
                                             "expected_sha256": self.sha, "expected_size": len(self.bytes)}],
                                           clock=self.clock)

    def test_claim_upload_complete(self):
        job = self.adapter.claim("agent-1")
        self.assertEqual(job["job_id"], "j1")
        self.assertNotIn("object_key", job)
        self.assertEqual(job["upload_authorization"], "scoped-auth-1")
        proof = self.adapter.upload(job, self.bytes)
        self.adapter.complete("j1", "agent-1", proof["sha256"], proof["size_bytes"])
        self.assertEqual(self.adapter.jobs["j1"]["state"], "COMPLETED")
        self.assertIn("h-opaque-1", self.adapter.stored)

    def test_wrong_source_hash(self):
        job = self.adapter.claim("agent-1")
        with self.assertRaises(TransferError) as ctx:
            self.adapter.upload(job, b"tampered")
        self.assertEqual(ctx.exception.code, "SOURCE_HASH_MISMATCH")

    def test_stale_lease_rejected(self):
        job = self.adapter.claim("agent-1")
        proof = self.adapter.upload(job, self.bytes)
        self.clock.now += 301
        with self.assertRaises(TransferError) as ctx:
            self.adapter.complete("j1", "agent-1", proof["sha256"], proof["size_bytes"])
        self.assertEqual(ctx.exception.code, "STALE_LEASE")

    def test_expired_lease_reclaim(self):
        self.adapter.claim("agent-1")
        self.clock.now += 301
        again = self.adapter.claim("agent-2")
        self.assertEqual(self.adapter.jobs[again["job_id"]]["lease_owner"], "agent-2")


if __name__ == "__main__":
    unittest.main()
