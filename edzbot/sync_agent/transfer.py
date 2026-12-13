"""Pluggable R2 cache-fill transfer adapter (interface + local mock only).

The Cloudflare Worker side owns the R2 object key, the signed upload
authorization and the R2 control plane. The Sync Agent receives only an
opaque job handle and a one-object scoped upload authorization; it never sees
a raw R2 object key, bucket credential or S3 secret.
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
    """Local mock of the Worker-controlled cache-fill adapter.

    Job input fields: job_id, job_handle (opaque), upload_authorization
    (opaque one-object scope), expected_sha256, expected_size. The mock keeps
    the bytes under the opaque handle; no object key is ever exposed.
    """

    def __init__(self, jobs, *, clock=time.time, lease_seconds=300):
        for job in jobs:
            if "object_key" in job:
                raise ValueError("object_key must not be given to the Sync Agent")
        self.jobs = {job["job_id"]: dict(job, state="QUEUED", lease_owner=None, lease_expires=0) for job in jobs}
        self.stored = {}
        self.clock = clock
        self.lease_seconds = lease_seconds

    def claim(self, worker_id):
        for job in self.jobs.values():
            expired = job["state"] == "CLAIMED" and job["lease_expires"] < self.clock()
            if job["state"] == "QUEUED" or expired:
                job.update(state="CLAIMED", lease_owner=worker_id,
                           lease_expires=self.clock() + self.lease_seconds)
                return {"job_id": job["job_id"], "job_handle": job["job_handle"],
                        "upload_authorization": job["upload_authorization"],
                        "expected_sha256": job["expected_sha256"],
                        "expected_size": job["expected_size"],
                        "lease_expires_at": job["lease_expires"]}
        return None

    def upload(self, job, source_bytes):
        if not job.get("upload_authorization"):
            raise TransferError("MISSING_AUTHORIZATION", retryable=False)
        sha = hashlib.sha256(source_bytes).hexdigest()
        if sha != job["expected_sha256"] or len(source_bytes) != job["expected_size"]:
            raise TransferError("SOURCE_HASH_MISMATCH", retryable=False)
        self.stored[job["job_handle"]] = source_bytes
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
