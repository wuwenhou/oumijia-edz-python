"""Pluggable R2 cache-fill transfer adapter (interface + local mock only).

The Cloudflare Worker side owns the signed upload URL and the R2 control plane.
The Sync Agent never stores Cloudflare S3 credentials and never mutates R2
directly; it only drives an adapter that the Worker interface implements.
"""
from __future__ import annotations

import hashlib
import time


class TransferError(Exception):
    def __init__(self, code, retryable=False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)


class TransferAdapter:
    """Interface the Sync Agent depends on (implemented by the Worker client)."""

    def claim(self, worker_id):
        raise NotImplementedError

    def upload(self, job, source_bytes):
        raise NotImplementedError

    def complete(self, job_id, worker_id, sha256, size_bytes):
        raise NotImplementedError

    def fail(self, job_id, worker_id, reason, retryable):
        raise NotImplementedError


class MockTransferAdapter(TransferAdapter):
    """Local mock of the Worker-controlled cache-fill adapter."""

    def __init__(self, jobs, *, clock=time.time, lease_seconds=300):
        self.jobs = {job["job_id"]: dict(job, state="QUEUED", lease_owner=None, lease_expires=0) for job in jobs}
        self.objects = {}
        self.clock = clock
        self.lease_seconds = lease_seconds

    def claim(self, worker_id):
        for job in self.jobs.values():
            expired = job["state"] == "CLAIMED" and job["lease_expires"] < self.clock()
            if job["state"] == "QUEUED" or expired:
                job.update(state="CLAIMED", lease_owner=worker_id,
                           lease_expires=self.clock() + self.lease_seconds)
                return dict(job)
        return None

    def upload(self, job, source_bytes):
        sha = hashlib.sha256(source_bytes).hexdigest()
        if sha != job["expected_sha256"] or len(source_bytes) != job["expected_size"]:
            raise TransferError("SOURCE_HASH_MISMATCH", retryable=False)
        self.objects[job["object_key"]] = source_bytes
        return {"sha256": sha, "size_bytes": len(source_bytes)}

    def complete(self, job_id, worker_id, sha256, size_bytes):
        job = self.jobs[job_id]
        if job["lease_owner"] != worker_id or job["lease_expires"] < self.clock():
            raise TransferError("STALE_LEASE", retryable=False)
        if sha256 != job["expected_sha256"] or size_bytes != job["expected_size"]:
            raise TransferError("VERIFY_MISMATCH", retryable=False)
        job["state"] = "COMPLETED"

    def fail(self, job_id, worker_id, reason, retryable):
        job = self.jobs[job_id]
        if job["lease_owner"] != worker_id:
            raise TransferError("STALE_LEASE", retryable=False)
        job["state"] = "RETRYABLE_FAILED" if retryable else "PERMANENT_FAILED"
        job["fail_reason"] = reason
