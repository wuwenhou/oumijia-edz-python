"""Private read-only EDZ catalog and verified Telegram download API.

The HTTP listener is deliberately loopback-only. Put Tailscale Serve in front of
it; never bind this service directly to a public interface.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from .archive import safe_basename, sha256_file

log = logging.getLogger(__name__)
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


class EdzLibraryApi:
    def __init__(self, cfg, db, telegram_client, target):
        self.cfg = cfg
        self.db = db
        self.client = telegram_client
        self.target = target
        self.host = cfg.library_api_host
        self.port = cfg.library_api_port
        self.token = cfg.library_api_token
        self.max_downloads = cfg.library_api_max_downloads
        self.max_download_bytes = cfg.library_api_max_download_bytes
        self.reserve_bytes = cfg.reserve_bytes
        self.root = cfg.data / "api-downloads"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.root.chmod(0o700)
        except OSError:
            pass
        self.server = None
        self._tasks: dict[str, asyncio.Task] = {}
        self._semaphore = asyncio.Semaphore(self.max_downloads)
        self._ensure_schema()
        self._recover_jobs()

    def _ensure_schema(self):
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS library_download_jobs (
                job_id TEXT PRIMARY KEY,
                sha256 TEXT NOT NULL,
                file_name TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                status TEXT NOT NULL,
                bytes_done INTEGER NOT NULL DEFAULT 0,
                file_path TEXT,
                error TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )
        """)
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_jobs_sha_status "
            "ON library_download_jobs(sha256,status,created_at)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_library_jobs_expiry "
            "ON library_download_jobs(expires_at)"
        )

    def _recover_jobs(self):
        now = time.time()
        self.db.execute(
            """UPDATE library_download_jobs
               SET status='interrupted', error='Server restarted during download',
                   updated_at=?
               WHERE status IN ('queued','downloading')""",
            (now,),
        )
        for partial in self.root.glob("*/download.partial"):
            try:
                partial.unlink()
            except OSError:
                log.warning("Could not remove interrupted EDZ API partial: %s", partial)

    async def start(self):
        if not self.token:
            log.info("EDZ Library API disabled: EDZ_LIBRARY_API_TOKEN is not configured")
            return False
        if len(self.token) < 32:
            raise ValueError("EDZ_LIBRARY_API_TOKEN must contain at least 32 characters")
        if self.host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("EDZ Library API must bind to loopback; use Tailscale Serve as proxy")
        if not (1 <= self.port <= 65535):
            raise ValueError("EDZ Library API port is outside the valid range")
        if not (1 <= self.max_downloads <= 4):
            raise ValueError("EDZ Library API concurrent download limit must be between 1 and 4")
        if self.max_download_bytes < 1024:
            raise ValueError("EDZ_LIBRARY_API_MAX_DOWNLOAD_GIB is too small")
        self.server = await asyncio.start_server(
            self._handle_connection, self.host, self.port, limit=32768
        )
        sockets = self.server.sockets or []
        bound = ",".join(str(sock.getsockname()) for sock in sockets)
        log.info("EDZ Library API listening on loopback: %s", bound)
        return True

    async def stop(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None
        active = list(self._tasks.values())
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        self._tasks.clear()

    def _artifact(self, sha256: str):
        return self.db.execute(
            """SELECT sha256,file_name,size_bytes,source_message,origin,brand,
                      part_number,validation,state,target_message,created_at,updated_at
               FROM artifacts
               WHERE sha256=? AND state='posted' AND target_message IS NOT NULL
                 AND lower(validation) NOT LIKE '%unverified%'
                 AND lower(validation) NOT LIKE '%unproven%'""",
            (sha256.lower(),),
        ).fetchone()

    def _search(self, query: str, brand: str, limit: int, offset: int):
        where = [
            "state='posted'",
            "target_message IS NOT NULL",
            "lower(validation) NOT LIKE '%unverified%'",
            "lower(validation) NOT LIKE '%unproven%'",
        ]
        args: list[Any] = []
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = "%" + escaped + "%"
            where.append(
                "(part_number LIKE ? ESCAPE '\\' COLLATE NOCASE "
                "OR file_name LIKE ? ESCAPE '\\' COLLATE NOCASE "
                "OR brand LIKE ? ESCAPE '\\' COLLATE NOCASE)"
            )
            args.extend((like, like, like))
        if brand and brand.casefold() not in ("all", "*"):
            where.append("brand = ? COLLATE NOCASE")
            args.append(brand)
        clause = " AND ".join(where)
        total = self.db.execute(
            "SELECT COUNT(*) AS n FROM artifacts WHERE " + clause, tuple(args)
        ).fetchone()["n"]
        rows = self.db.execute(
            """SELECT sha256,file_name,size_bytes,brand,part_number,validation,
                      origin,created_at,updated_at
               FROM artifacts WHERE """ + clause +
            " ORDER BY brand COLLATE NOCASE,part_number COLLATE NOCASE,file_name COLLATE NOCASE "
            "LIMIT ? OFFSET ?",
            tuple(args) + (limit, offset),
        ).fetchall()
        return {
            "items": [self._public_artifact(row) for row in rows],
            "total": int(total),
            "limit": limit,
            "offset": offset,
        }

    @staticmethod
    def _public_artifact(row):
        return {
            "sha256": row["sha256"],
            "file_name": row["file_name"],
            "size_bytes": int(row["size_bytes"]),
            "brand": row["brand"],
            "part_number": row["part_number"],
            "validation": row["validation"],
            "origin": row["origin"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _create_job(self, artifact):
        sha = artifact["sha256"]
        active = self.db.execute(
            """SELECT job_id,status,file_name,size_bytes,file_path
               FROM library_download_jobs
               WHERE sha256=? AND status IN ('queued','downloading','ready')
               ORDER BY created_at DESC LIMIT 1""",
            (sha,),
        ).fetchone()
        if active is not None:
            if active["status"] != "ready":
                active_dict = dict(active)
                active_dict.pop("file_path", None)
                return active_dict, False
            cached = Path(active["file_path"] or "")
            if (cached.is_file() and cached.stat().st_size == int(active["size_bytes"])):
                active_dict = dict(active)
                active_dict.pop("file_path", None)
                return active_dict, False
            # A stale cache must never return a permanently broken ready job.
            self.db.execute(
                "UPDATE library_download_jobs SET status='failed',error='Verified cache missing or size mismatch',updated_at=? WHERE job_id=?",
                (time.time(), active["job_id"]),
            )

        job_id = uuid.uuid4().hex
        now = time.time()
        self.db.execute(
            """INSERT INTO library_download_jobs
               (job_id,sha256,file_name,size_bytes,status,bytes_done,created_at,updated_at,expires_at)
               VALUES(?,?,?,?, 'queued',0,?,?,?)""",
            (job_id, sha, artifact["file_name"], int(artifact["size_bytes"]),
             now, now, now + 24 * 3600),
        )
        job = {
            "job_id": job_id,
            "sha256": sha,
            "file_name": artifact["file_name"],
            "size_bytes": int(artifact["size_bytes"]),
            "status": "queued",
        }
        return job, True

    async def _start_download(self, job_id: str, artifact):
        task = asyncio.create_task(self._download_job(job_id, dict(artifact)))
        self._tasks[job_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(job_id, None))

    async def _download_job(self, job_id: str, artifact):
        async with self._semaphore:
            folder = self.root / job_id
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            partial = folder / "download.partial"
            final = folder / safe_basename(artifact["file_name"])
            try:
                self.db.execute(
                    "UPDATE library_download_jobs SET status='downloading',updated_at=? WHERE job_id=?",
                    (time.time(), job_id),
                )
                size = int(artifact["size_bytes"])
                if size <= 0 or size > self.max_download_bytes:
                    raise ValueError("EDZ size exceeds the configured download limit")
                free = shutil.disk_usage(self.root).free
                if free < size + self.reserve_bytes:
                    raise OSError("Not enough free disk space for a verified EDZ download")

                message = await self.client.get_messages(
                    self.target, ids=int(artifact["target_message"])
                )
                if message is None or not getattr(message, "document", None):
                    raise RuntimeError("Telegram destination message is missing or has no document")
                if getattr(message, "noforwards", False):
                    raise PermissionError("Telegram destination document is protected")
                doc_size = int(getattr(message.document, "size", 0) or 0)
                if doc_size != size:
                    raise ValueError("Telegram document size does not match the catalog record")

                last_progress = [0, time.monotonic()]

                def progress(current, total):
                    now_mono = time.monotonic()
                    if current == total or current - last_progress[0] >= 1024 * 1024 or now_mono - last_progress[1] >= 2:
                        self.db.execute(
                            "UPDATE library_download_jobs SET bytes_done=?,updated_at=? WHERE job_id=?",
                            (int(current), time.time(), job_id),
                        )
                        last_progress[0] = int(current)
                        last_progress[1] = now_mono

                downloaded = await self.client.download_media(
                    message, file=str(partial), progress_callback=progress
                )
                if not downloaded:
                    raise RuntimeError("Telegram did not return a downloaded file path")
                downloaded_path = Path(downloaded)
                if not downloaded_path.is_file():
                    raise RuntimeError("Telegram download output is missing")
                if downloaded_path.stat().st_size != size:
                    raise ValueError("Downloaded EDZ size does not match the catalog record")

                digest = await asyncio.to_thread(sha256_file, downloaded_path)
                if digest.lower() != artifact["sha256"].lower():
                    raise ValueError("Downloaded EDZ SHA-256 does not match the catalog record")
                if downloaded_path != final:
                    os.replace(str(downloaded_path), str(final))

                self.db.execute(
                    """UPDATE library_download_jobs
                       SET status='ready',bytes_done=?,file_path=?,error=NULL,updated_at=?
                       WHERE job_id=?""",
                    (size, str(final), time.time(), job_id),
                )
                log.info("EDZ Library download verified: %s (%s)", artifact["file_name"], job_id)
            except asyncio.CancelledError:
                self.db.execute(
                    "UPDATE library_download_jobs SET status='interrupted',error='Server stopping',updated_at=? WHERE job_id=?",
                    (time.time(), job_id),
                )
                raise
            except Exception as ex:
                message = str(ex).replace("\r", " ").replace("\n", " ")[:500]
                self.db.execute(
                    "UPDATE library_download_jobs SET status='failed',error=?,updated_at=? WHERE job_id=?",
                    (message, time.time(), job_id),
                )
                log.exception("EDZ Library download failed for job %s", job_id)
                try:
                    if partial.exists():
                        partial.unlink()
                except OSError:
                    pass

    async def _cleanup_expired(self):
        now = time.time()
        rows = self.db.execute(
            "SELECT job_id FROM library_download_jobs WHERE expires_at < ?",
            (now,),
        ).fetchall()
        for row in rows:
            job_id = row["job_id"]
            task = self._tasks.get(job_id)
            if task and not task.done():
                continue
            shutil.rmtree(self.root / job_id, ignore_errors=True)
            self.db.execute("DELETE FROM library_download_jobs WHERE job_id=?", (job_id,))

    async def _handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
            if len(raw) > 32768:
                await self._send_json(writer, 431, {"error": "headers_too_large"})
                return
            lines = raw.decode("iso-8859-1").split("\r\n")
            parts = lines[0].split(" ")
            if len(parts) != 3 or parts[2] not in ("HTTP/1.0", "HTTP/1.1"):
                await self._send_json(writer, 400, {"error": "bad_request"})
                return
            method, target, _ = parts
            headers = {}
            for line in lines[1:]:
                if not line:
                    continue
                if ":" not in line:
                    await self._send_json(writer, 400, {"error": "bad_header"})
                    return
                key, value = line.split(":", 1)
                headers[key.strip().lower()] = value.strip()

            supplied = headers.get("authorization", "")
            expected = "Bearer " + self.token
            if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
                await self._send_json(writer, 401, {"error": "unauthorized"})
                return

            body = b""
            if method == "POST":
                try:
                    length = int(headers.get("content-length", "0"))
                except ValueError:
                    length = -1
                if length < 0 or length > 16384:
                    await self._send_json(writer, 413, {"error": "invalid_body_size"})
                    return
                body = await asyncio.wait_for(reader.readexactly(length), timeout=10) if length else b""

            await self._route(method, target, headers, body, writer)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            await self._send_json(writer, 400, {"error": "incomplete_request"})
        except asyncio.TimeoutError:
            await self._send_json(writer, 408, {"error": "request_timeout"})
        except ConnectionError:
            pass
        except Exception:
            log.exception("EDZ Library API request failed")
            try:
                await self._send_json(writer, 500, {"error": "internal_error"})
            except Exception:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _route(self, method, raw_target, headers, body, writer):
        parsed = urllib.parse.urlsplit(raw_target)
        path = parsed.path.rstrip("/") or "/"
        if path.startswith("/edz-library/"):
            path = path[len("/edz-library"):]
        elif path == "/edz-library":
            path = "/"
        await self._cleanup_expired()
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        if method == "GET" and path == "/api/v1/health":
            await self._send_json(writer, 200, {"ok": True, "service": "oumijia-edz-library", "api_version": 1})
            return

        if method == "GET" and path == "/api/v1/edz":
            q = query.get("q", query.get("query", [""]))[0].strip()[:120]
            brand = query.get("brand", [""])[0].strip()[:100]
            limit = self._bounded_int(query.get("limit", ["30"])[0], 30, 1, 100)
            offset = self._bounded_int(query.get("offset", ["0"])[0], 0, 0, 1000000)
            await self._send_json(writer, 200, self._search(q, brand, limit, offset))
            return

        prefix = "/api/v1/edz/"
        if method == "GET" and path.startswith(prefix):
            sha = path[len(prefix):]
            if not _SHA256.fullmatch(sha):
                await self._send_json(writer, 400, {"error": "invalid_sha256"})
                return
            artifact = self._artifact(sha)
            if artifact is None:
                await self._send_json(writer, 404, {"error": "edz_not_found_or_not_downloadable"})
                return
            await self._send_json(writer, 200, {"item": self._public_artifact(artifact)})
            return

        if method == "POST" and path == "/api/v1/downloads":
            try:
                payload = json.loads(body.decode("utf-8"))
                sha = str(payload.get("sha256", "")).strip()
            except (ValueError, UnicodeDecodeError, AttributeError):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            if not _SHA256.fullmatch(sha):
                await self._send_json(writer, 400, {"error": "invalid_sha256"})
                return
            artifact = self._artifact(sha)
            if artifact is None:
                await self._send_json(writer, 404, {"error": "edz_not_found_or_not_downloadable"})
                return
            job, created = self._create_job(artifact)
            if created:
                await self._start_download(job["job_id"], artifact)
            await self._send_json(writer, 202, job)
            return

        if method == "GET" and path.startswith("/api/v1/downloads/"):
            tail = path[len("/api/v1/downloads/"):]
            if tail.endswith("/content"):
                job_id = tail[:-len("/content")]
                await self._send_download_content(job_id, headers, writer)
                return
            if not re.fullmatch(r"[0-9a-f]{32}", tail):
                await self._send_json(writer, 400, {"error": "invalid_job_id"})
                return
            row = self.db.execute(
                """SELECT job_id,sha256,file_name,size_bytes,status,bytes_done,error,
                          created_at,updated_at,expires_at
                   FROM library_download_jobs WHERE job_id=?""",
                (tail,),
            ).fetchone()
            if row is None:
                await self._send_json(writer, 404, {"error": "job_not_found"})
                return
            if row["expires_at"] < time.time():
                await self._send_json(writer, 410, {"error": "job_expired"})
                return
            await self._send_json(writer, 200, dict(row))
            return

        if method == "DELETE" and path.startswith("/api/v1/downloads/"):
            job_id = path[len("/api/v1/downloads/"):]
            if not re.fullmatch(r"[0-9a-f]{32}", job_id):
                await self._send_json(writer, 400, {"error": "invalid_job_id"})
                return
            task = self._tasks.get(job_id)
            row = self.db.execute(
                "SELECT job_id,status FROM library_download_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                await self._send_json(writer, 404, {"error": "job_not_found"})
                return
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            folder = self.root / job_id
            if folder.exists():
                shutil.rmtree(folder, ignore_errors=True)
            self.db.execute(
                "UPDATE library_download_jobs SET status='cancelled',error=NULL,file_path=NULL,updated_at=? WHERE job_id=?",
                (time.time(), job_id),
            )
            await self._send_json(writer, 200, {"job_id": job_id, "status": "cancelled"})
            return

        await self._send_json(writer, 404, {"error": "not_found"})

    async def _send_download_content(self, job_id, headers, writer):
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            await self._send_json(writer, 400, {"error": "invalid_job_id"})
            return
        row = self.db.execute(
            """SELECT file_name,size_bytes,status,file_path,expires_at
               FROM library_download_jobs WHERE job_id=?""",
            (job_id,),
        ).fetchone()
        if row is None:
            await self._send_json(writer, 404, {"error": "job_not_found"})
            return
        if row["expires_at"] < time.time():
            await self._send_json(writer, 410, {"error": "job_expired"})
            return
        if row["status"] != "ready" or not row["file_path"]:
            await self._send_json(writer, 409, {"error": "download_not_ready", "status": row["status"]})
            return
        path = Path(row["file_path"]).resolve()
        if path.parent != (self.root / job_id).resolve() or not path.is_file():
            await self._send_json(writer, 404, {"error": "verified_file_missing"})
            return
        total = int(row["size_bytes"])
        if total <= 0 or path.stat().st_size != total:
            await self._send_json(writer, 409, {"error": "verified_file_size_changed"})
            return
        start, end, status = 0, total - 1, 200
        range_header = headers.get("range", "")
        if range_header:
            match = _RANGE.fullmatch(range_header.strip())
            if not match:
                await self._send_json(writer, 416, {"error": "invalid_range"})
                return
            left, right = match.groups()
            if not left:
                suffix = int(right or 0)
                if suffix <= 0:
                    await self._send_json(writer, 416, {"error": "invalid_range"})
                    return
                start = max(0, total - suffix)
            else:
                start = int(left)
                if right:
                    end = int(right)
            if start >= total or end < start:
                await self._send_json(writer, 416, {"error": "range_not_satisfiable"})
                return
            end = min(end, total - 1)
            status = 206
        length = end - start + 1
        name = safe_basename(row["file_name"])
        encoded_name = urllib.parse.quote(name, safe="")
        reason = "Partial Content" if status == 206 else "OK"
        response = (
            f"HTTP/1.1 {status} {reason}\r\n"
            "Connection: close\r\n"
            "Content-Type: application/octet-stream\r\n"
            f"Content-Length: {length}\r\n"
            f"Content-Disposition: attachment; filename=\"edz-download.edz\"; filename*=UTF-8''{encoded_name}\r\n"
            "Accept-Ranges: bytes\r\n"
        )
        if status == 206:
            response += f"Content-Range: bytes {start}-{end}/{total}\r\n"
        writer.write((response + "\r\n").encode("ascii"))
        await writer.drain()
        with path.open("rb") as stream:
            stream.seek(start)
            remaining = length
            while remaining:
                chunk = await asyncio.to_thread(stream.read, min(1024 * 1024, remaining))
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
                remaining -= len(chunk)

    @staticmethod
    def _bounded_int(value, default, minimum, maximum):
        try:
            return max(minimum, min(maximum, int(value)))
        except (TypeError, ValueError):
            return default

    @staticmethod
    async def _send_json(writer, status, payload):
        labels = {
            200: "OK", 202: "Accepted", 400: "Bad Request", 401: "Unauthorized",
            404: "Not Found", 408: "Request Timeout", 409: "Conflict",
            410: "Gone", 413: "Payload Too Large", 416: "Range Not Satisfiable",
            431: "Request Header Fields Too Large", 500: "Internal Server Error",
        }
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        reason = labels.get(status, "Error")
        writer.write(
            (f"HTTP/1.1 {status} {reason}\r\n"
             "Connection: close\r\n"
             "Content-Type: application/json; charset=utf-8\r\n"
             "Cache-Control: no-store\r\n"
             f"Content-Length: {len(data)}\r\n\r\n").encode("ascii") + data
        )
        await writer.drain()
