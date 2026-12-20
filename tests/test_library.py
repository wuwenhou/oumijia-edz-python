"""Tests for the private EDZ library API (Tool Oumijia connection)."""
from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from edz_lite import db as dbm
from edz_lite.library import LibraryApi, LibraryConfig, LibraryError
from edz_lite.transport import FakeTransport

TOKEN = "t" * 40
DEST = -1004349174061


def _seed(db_path: Path, rows: list[dict]) -> None:
    conn = dbm.open_store(db_path)
    try:
        with dbm.transaction(conn):
            for row in rows:
                dbm.insert_upload(
                    conn,
                    file_name=row["file_name"],
                    kind=row.get("kind", "EDZ"),
                    size_bytes=row["size_bytes"],
                    sent_utc=row.get("sent_utc", "2026-12-19 10:00:00"),
                    sent_vn=row.get("sent_vn", "2026-12-19 17:00:00"),
                    message_id=row["message_id"],
                    chat_id=row.get("chat_id", DEST),
                    note=row.get("note"),
                )
    finally:
        conn.close()


def _request(port: int, method: str, path: str, *, token: str = TOKEN, body=None, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    req.add_header("Authorization", "Bearer " + token)
    if body is not None:
        req.data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def _json(raw: bytes):
    return json.loads(raw.decode("utf-8"))


class ApiHarness:
    def __init__(self, tmp_path: Path, rows: list[dict], files: dict[tuple[int, int], bytes]):
        self.db_path = tmp_path / "control.sqlite3"
        self.data_dir = tmp_path / "data"
        _seed(self.db_path, rows)
        documents: dict[tuple[int, int], Path] = {}
        for index, ((chat_id, message_id), payload) in enumerate(files.items()):
            path = tmp_path / f"fixture-{index}.edz"
            path.write_bytes(payload)
            documents[(chat_id, message_id)] = path
        self.transport = FakeTransport(files=documents)
        self.config = LibraryConfig(token=TOKEN, host="127.0.0.1", port=0, max_downloads=1)
        self.api = LibraryApi(self.db_path, self.transport, self.config, self.data_dir)

    def __enter__(self) -> "ApiHarness":
        self.port = self.api.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.api.stop()


def _wait_job(port: int, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, raw, _ = _request(port, "GET", f"/api/v1/downloads/{job_id}")
        assert status == 200, raw
        job = _json(raw)
        if job["status"] in ("ready", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError("download job did not finish in time")


EDZ_BYTES = b"7z\xbc\xaf\x27\x1c" + b"oumijia-edz-payload" * 50
EDZ_SHA = hashlib.sha256(EDZ_BYTES).hexdigest()


def test_config_env_and_validation(monkeypatch):
    monkeypatch.setenv("EDZ_LITE_LIBRARY_TOKEN", TOKEN)
    monkeypatch.setenv("EDZ_LITE_LIBRARY_PORT", "19476")
    cfg = LibraryConfig.from_env()
    assert cfg.configured and cfg.port == 19476
    cfg.validate()
    summary = cfg.safe_summary()
    assert TOKEN not in json.dumps(summary)

    bad = LibraryConfig(token=TOKEN, host="0.0.0.0")
    with pytest.raises(LibraryError):
        bad.validate()
    # Container deployment: explicit opt-in for a host-loopback-only port publish.
    LibraryConfig(token=TOKEN, host="0.0.0.0", allow_non_loopback=True).validate()
    with pytest.raises(LibraryError):
        LibraryConfig(token=TOKEN, host="192.168.1.4", allow_non_loopback=True).validate()
    with pytest.raises(LibraryError):
        LibraryConfig(token="short").validate()


def test_health_auth_and_bad_requests(tmp_path):
    with ApiHarness(tmp_path, [], {}) as harness:
        status, raw, _ = _request(harness.port, "GET", "/api/v1/health")
        assert status == 200 and _json(raw)["ok"] is True
        status, _, _ = _request(harness.port, "GET", "/api/v1/health", token="x" * 40)
        assert status == 401
        status, raw, _ = _request(harness.port, "GET", "/api/v1/nope")
        assert status == 404
        status, raw, _ = _request(harness.port, "POST", "/api/v1/downloads", body={"artifact_id": "u999"})
        assert status == 404
        status, raw, _ = _request(harness.port, "POST", "/api/v1/downloads", body={"artifact_id": "bad"})
        assert status == 404


def test_search_detail_and_brand_hint(tmp_path):
    rows = [
        {"file_name": "BUR.X20cBC0087.edz", "size_bytes": len(EDZ_BYTES), "message_id": 10,
         "note": "Nguồn: B&R Industrial Automation.7z (STT 1, Message ID 1753)"},
        {"file_name": "SIE.3RT2015.edz", "size_bytes": 1234, "message_id": 11,
         "note": "Nguồn: Siemens.7z (STT 2, Message ID 99)"},
        {"file_name": "catalog.csv", "kind": "Khác", "size_bytes": 5, "message_id": 12, "note": ""},
    ]
    with ApiHarness(tmp_path, rows, {}) as harness:
        status, raw, _ = _request(harness.port, "GET", "/api/v1/edz?q=X20c&limit=10")
        assert status == 200
        payload = _json(raw)
        assert payload["total"] == 1
        item = payload["items"][0]
        assert item["artifact_id"] == "u1" and item["file_name"] == "BUR.X20cBC0087.edz"
        assert item["sha256"] == ""
        assert item["size_bytes"] == len(EDZ_BYTES)

        status, raw, _ = _request(harness.port, "GET", "/api/v1/edz?brand=Siemens")
        payload = _json(raw)
        assert [i["file_name"] for i in payload["items"]] == ["SIE.3RT2015.edz"]

        status, raw, _ = _request(harness.port, "GET", "/api/v1/edz?q=")
        assert _json(raw)["total"] == 2  # the CSV is not an EDZ

        status, raw, _ = _request(harness.port, "GET", "/api/v1/edz/u1")
        assert status == 200 and _json(raw)["item"]["artifact_id"] == "u1"
        status, _, _ = _request(harness.port, "GET", "/api/v1/edz/u999")
        assert status == 404


def test_download_verified_cached_and_range(tmp_path):
    rows = [{"file_name": "BUR.X20cBC0087.edz", "size_bytes": len(EDZ_BYTES), "message_id": 10}]
    with ApiHarness(tmp_path, rows, {(DEST, 10): EDZ_BYTES}) as harness:
        status, raw, _ = _request(harness.port, "POST", "/api/v1/downloads", body={"artifact_id": "u1"})
        assert status == 202
        job = _json(raw)
        job = _wait_job(harness.port, job["job_id"])
        assert job["status"] == "ready"
        assert job["sha256"] == EDZ_SHA
        assert job["bytes_done"] == len(EDZ_BYTES)

        status, content, headers = _request(
            harness.port, "GET", f"/api/v1/downloads/{job['job_id']}/content"
        )
        assert status == 200 and content == EDZ_BYTES
        assert headers.get("Accept-Ranges") == "bytes"

        status, part, headers = _request(
            harness.port, "GET", f"/api/v1/downloads/{job['job_id']}/content",
            headers={"Range": "bytes=4-17"},
        )
        assert status == 206 and part == EDZ_BYTES[4:18]
        assert headers.get("Content-Range") == f"bytes 4-17/{len(EDZ_BYTES)}"

        # A second request reuses the verified ready job.
        status, raw, _ = _request(harness.port, "POST", "/api/v1/downloads", body={"artifact_id": "u1"})
        assert _json(raw)["job_id"] == job["job_id"]

        # The hash is cached and now visible in search + usable as identity.
        status, raw, _ = _request(harness.port, "GET", "/api/v1/edz?q=BUR")
        assert _json(raw)["items"][0]["sha256"] == EDZ_SHA
        status, raw, _ = _request(harness.port, "POST", "/api/v1/downloads", body={"sha256": EDZ_SHA})
        assert status == 202

        # Public tables are untouched by library jobs.
        conn = dbm.open_readonly(harness.db_path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
        finally:
            conn.close()


def test_download_size_mismatch_fails(tmp_path):
    rows = [{"file_name": "BROKEN.edz", "size_bytes": len(EDZ_BYTES) + 10, "message_id": 20}]
    with ApiHarness(tmp_path, rows, {(DEST, 20): EDZ_BYTES}) as harness:
        status, raw, _ = _request(harness.port, "POST", "/api/v1/downloads", body={"artifact_id": "u1"})
        job = _wait_job(harness.port, _json(raw)["job_id"])
        assert job["status"] == "failed"
        assert "Kích thước" in (job["error"] or "")
        assert not list((harness.data_dir / "library" / "jobs" / job["job_id"]).glob("*.edz"))
        status, raw, _ = _request(harness.port, "GET", f"/api/v1/downloads/{job['job_id']}/content")
        assert status == 409


def test_known_hash_mismatch_fails(tmp_path):
    rows = [{"file_name": "TAMPERED.edz", "size_bytes": len(EDZ_BYTES), "message_id": 30}]
    with ApiHarness(tmp_path, rows, {(DEST, 30): EDZ_BYTES}) as harness:
        conn = dbm.open_store(harness.db_path)
        try:
            with dbm.transaction(conn):
                conn.execute(
                    "INSERT INTO library_hashes(upload_stt, sha256, size_bytes, computed_at) "
                    "VALUES(1, ?, ?, '2026-12-19 00:00:00')",
                    ("0" * 64, len(EDZ_BYTES)),
                )
        finally:
            conn.close()
        status, raw, _ = _request(harness.port, "POST", "/api/v1/downloads", body={"artifact_id": "u1"})
        job = _wait_job(harness.port, _json(raw)["job_id"])
        assert job["status"] == "failed"
        assert "SHA-256" in (job["error"] or "")


def test_cancel_ready_job_removes_file(tmp_path):
    rows = [{"file_name": "CANCEL.edz", "size_bytes": len(EDZ_BYTES), "message_id": 40}]
    with ApiHarness(tmp_path, rows, {(DEST, 40): EDZ_BYTES}) as harness:
        status, raw, _ = _request(harness.port, "POST", "/api/v1/downloads", body={"artifact_id": "u1"})
        job = _wait_job(harness.port, _json(raw)["job_id"])
        assert job["status"] == "ready"
        status, raw, _ = _request(harness.port, "DELETE", f"/api/v1/downloads/{job['job_id']}")
        assert status == 200 and _json(raw)["status"] == "cancelled"
        assert not (harness.data_dir / "library" / "jobs" / job["job_id"]).exists()
        status, _, _ = _request(harness.port, "GET", f"/api/v1/downloads/{job['job_id']}/content")
        assert status == 409
