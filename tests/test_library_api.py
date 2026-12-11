from __future__ import annotations

import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from edzbot.db import DB
from edzbot.library_api import EdzLibraryApi


class FakeClient:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.calls = 0

    async def get_messages(self, target, ids):
        self.calls += 1
        return SimpleNamespace(
            id=ids,
            document=SimpleNamespace(size=len(self.payload)),
            noforwards=False,
        )

    async def download_media(self, message, file, progress_callback=None):
        Path(file).write_bytes(self.payload)
        if progress_callback:
            progress_callback(len(self.payload), len(self.payload))
        return file


class Config:
    def __init__(self, root: Path, port: int = 0):
        self.data = root
        self.library_api_host = "127.0.0.1"
        self.library_api_port = port
        self.library_api_token = "test-token-" + "x" * 40
        self.library_api_max_downloads = 2
        self.library_api_max_download_bytes = 10 * 1024 * 1024
        self.reserve_bytes = 0


class LibraryApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = DB(self.root / "state.sqlite3")
        self.payload = b"valid-test-edz-bytes"
        self.sha = hashlib.sha256(self.payload).hexdigest()
        now = 1_800_000_000.0
        self.db.execute(
            """INSERT INTO artifacts
               (sha256,file_name,path,size_bytes,source_message,origin,brand,part_number,
                validation,state,target_message,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (self.sha, "TEST-123.edz", "/not-used/TEST-123.edz", len(self.payload),
             12, "direct", "Siemens", "TEST-123", "source_original", "posted", 987,
             now, now),
        )
        self.other_sha = "a" * 64
        self.db.execute(
            """INSERT INTO artifacts
               (sha256,file_name,path,size_bytes,source_message,origin,brand,part_number,
                validation,state,target_message,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (self.other_sha, "HELD.edz", "/not-used/HELD.edz", 100, 13, "direct",
             "Siemens", "HELD-1", "source_original", "held", 988, now, now),
        )
        self.client = FakeClient(self.payload)
        self.cfg = Config(self.root)
        self.api = EdzLibraryApi(self.cfg, self.db, self.client, target=object())
        self.api.server = await asyncio.start_server(
            self.api._handle_connection, "127.0.0.1", 0
        )
        self.port = self.api.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        await self.api.stop()
        self.db.close()
        self.temp.cleanup()

    async def request(self, method, path, body=None, token=None, extra_headers=None):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        headers = {
            "Host": "127.0.0.1",
            "Authorization": "Bearer " + (token or self.cfg.library_api_token),
            "Connection": "close",
        }
        if extra_headers:
            headers.update(extra_headers)
        data = json.dumps(body).encode() if body is not None else b""
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        request = f"{method} {path} HTTP/1.1\r\n"
        request += "".join(f"{key}: {value}\r\n" for key, value in headers.items())
        writer.write((request + "\r\n").encode() + data)
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        header, payload = response.split(b"\r\n\r\n", 1)
        status = int(header.split(b" ")[1])
        return status, header.decode("iso-8859-1"), payload

    async def test_auth_is_required(self):
        status, _, payload = await self.request("GET", "/api/v1/health", token="wrong")
        self.assertEqual(status, 401)
        self.assertIn(b"unauthorized", payload)

    async def test_search_only_returns_posted_records(self):
        status, _, payload = await self.request("GET", "/api/v1/edz?q=TEST&brand=Siemens")
        self.assertEqual(status, 200)
        data = json.loads(payload)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["part_number"], "TEST-123")

    async def test_download_job_is_verified_before_content(self):
        status, _, payload = await self.request(
            "POST", "/api/v1/downloads", {"sha256": self.sha}
        )
        self.assertEqual(status, 202)
        job = json.loads(payload)
        job_id = job["job_id"]

        state = "timeout"
        for _ in range(100):
            row = self.db.execute(
                "SELECT status FROM library_download_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if row and row["status"] in ("ready", "failed"):
                state = row["status"]
                break
            await asyncio.sleep(0.01)
        self.assertEqual(state, "ready")

        row = self.db.execute(
            "SELECT file_path FROM library_download_jobs WHERE job_id=?", (job_id,)
        ).fetchone()
        local = Path(row["file_path"])
        self.assertEqual(hashlib.sha256(local.read_bytes()).hexdigest(), self.sha)

        status, headers, content = await self.request(
            "GET", "/edz-library/api/v1/downloads/" + job_id + "/content",
            extra_headers={"Range": "bytes=0-3"},
        )
        self.assertEqual(status, 206)
        self.assertIn("Content-Range: bytes 0-3/", headers)
        self.assertEqual(content, self.payload[:4])

    async def test_held_artifact_cannot_be_downloaded(self):
        status, _, payload = await self.request(
            "POST", "/api/v1/downloads", {"sha256": self.other_sha}
        )
        self.assertEqual(status, 404)
        self.assertIn(b"not_downloadable", payload)

    async def test_delete_rejects_path_like_job_id(self):
        status, _, payload = await self.request(
            "DELETE", "/api/v1/downloads/../../outside"
        )
        self.assertEqual(status, 400)
        self.assertIn(b"invalid_job_id", payload)


if __name__ == "__main__":
    unittest.main()
