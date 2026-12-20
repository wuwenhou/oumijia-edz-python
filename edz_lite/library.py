"""Private read-only EDZ library API served by edz-lite.

The Tool Oumijia EPLAN add-in ("Kho EDZ") speaks a small bearer-token HTTP
API.  This module implements the server side on top of the edz-lite SQLite
catalogue and the destination Telegram channel:

* the catalogue is the public ``Uploads`` table (read-only) - every row is an
  EDZ that was posted to the destination channel ``chat_id/message_id``;
* a download job fetches the exact destination message through the shared
  reader transport, verifies size (and SHA-256 when already known) and serves
  the bytes with HTTP Range support;
* the SHA-256 of an artifact is not stored by Telegram.  It is therefore
  computed on the first verified download and cached in the internal
  ``library_hashes`` table (pre-filled from ``output_parts``).  The API
  returns an empty ``sha256`` until it is known and the Windows client uses
  the stable ``artifact_id`` (``u<Uploads.STT>``) to request the download;
* jobs live in the internal ``library_jobs`` table - the three public tables
  (Downloads / Uploads / Errors), the XLSX export and row history are never
  modified.

The listener is loopback-only by design; expose it through an SSH tunnel or
Tailscale Serve, never as a public listener.  Only the Python standard library
is used (asyncio streams, sqlite3, hashlib).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import shutil
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import db as dbm
from .names import safe_basename
from .notify import redact_secrets
from .tools import sha256_file

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 19475
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
MAX_BODY_BYTES = 16384
JOB_EXPIRED_GRACE = 3600.0

_ARTIFACT_ID = re.compile(r"^u(\d{1,12})$")
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_SAFE_ERROR = re.compile(r"[\r\n\t]+")


class LibraryError(RuntimeError):
    """Safe library error: never contains the API token."""


@dataclass
class LibraryConfig:
    token: str = ""
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    max_downloads: int = 2
    job_hours: float = 24.0
    disk_reserve_bytes: int = 5 * 1024**3
    enabled: bool = True
    # Docker bridge containers cannot be reached on host loopback unless the
    # API listens on the container interface and Docker publishes the port
    # with a 127.0.0.1 host binding.  This opt-in is required for that case.
    allow_non_loopback: bool = False

    @classmethod
    def from_env(cls) -> "LibraryConfig":
        enabled = _env_bool("EDZ_LITE_LIBRARY_ENABLED", True)
        return cls(
            token=os.environ.get("EDZ_LITE_LIBRARY_TOKEN", "").strip(),
            host=os.environ.get("EDZ_LITE_LIBRARY_HOST", DEFAULT_HOST).strip() or DEFAULT_HOST,
            port=_env_number("EDZ_LITE_LIBRARY_PORT", DEFAULT_PORT, int),
            max_downloads=_env_number("EDZ_LITE_LIBRARY_MAX_DOWNLOADS", 2, int),
            job_hours=_env_number("EDZ_LITE_LIBRARY_JOB_HOURS", 24.0, float),
            disk_reserve_bytes=int(
                _env_number("EDZ_LITE_LIBRARY_DISK_RESERVE_GB", 5.0, float) * 1024**3
            ),
            enabled=enabled,
            allow_non_loopback=_env_bool("EDZ_LITE_LIBRARY_ALLOW_NON_LOOPBACK", False),
        )

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.token)

    def validate(self) -> None:
        if len(self.token) < 32:
            raise LibraryError("EDZ_LITE_LIBRARY_TOKEN phải có ít nhất 32 ký tự")
        if self.host not in LOOPBACK_HOSTS:
            if not self.allow_non_loopback:
                raise LibraryError(
                    "EDZ Library API chỉ được bind loopback; dùng SSH tunnel hoặc Tailscale Serve"
                )
            if self.host not in ("0.0.0.0", "::"):
                raise LibraryError(
                    "Khi cho phép non-loopback chỉ được bind 0.0.0.0/:: và phải publish "
                    "cổng với host 127.0.0.1"
                )
        if not (0 <= int(self.port) <= 65535):
            raise LibraryError("EDZ_LITE_LIBRARY_PORT ngoài khoảng hợp lệ")
        if not (1 <= int(self.max_downloads) <= 4):
            raise LibraryError("EDZ_LITE_LIBRARY_MAX_DOWNLOADS phải trong khoảng 1-4")
        if float(self.job_hours) <= 0:
            raise LibraryError("EDZ_LITE_LIBRARY_JOB_HOURS phải lớn hơn 0")

    def safe_summary(self) -> dict[str, Any]:
        """Non-secret configuration for logs and CLI output (never the token)."""
        return {
            "enabled": bool(self.enabled),
            "configured": bool(self.token),
            "host": self.host,
            "port": int(self.port),
            "max_downloads": int(self.max_downloads),
            "job_hours": float(self.job_hours),
            "disk_reserve_gb": round(self.disk_reserve_bytes / 1024**3, 2),
            "allow_non_loopback": bool(self.allow_non_loopback),
        }


def _env_number(name: str, default: Any, cast) -> Any:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def _short_error(exc: BaseException, extra: list[str] | None = None) -> str:
    text = f"{type(exc).__name__}: {exc}"
    text = _SAFE_ERROR.sub(" ", redact_secrets(text, extra))
    return text[:500]


class LibraryApi:
    """Loopback HTTP API for searching Uploads and downloading from Telegram.

    ``start()`` runs the server in its own daemon thread with its own asyncio
    loop and SQLite connection; ``stop()`` shuts it down.  The transport is the
    same reader transport the pipeline uses (thread-safe by design).
    """

    def __init__(
        self,
        db_path: str | Path,
        transport: Any,
        config: LibraryConfig,
        data_dir: str | Path,
        *,
        now_fn=time.time,
    ) -> None:
        self.db_path = Path(db_path)
        self.transport = transport
        self.cfg = config
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "library"
        self.now_fn = now_fn
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._stop_event: asyncio.Event | None = None
        self._semaphore: asyncio.Semaphore | None = None
        self._tasks: dict[str, asyncio.Task] = {}
        self._conn = None
        self._ready = threading.Event()
        self._start_error: str | None = None
        self.bound_port: int | None = None

    # -- lifecycle -------------------------------------------------------
    def start(self, wait: float = 10.0) -> int:
        self.cfg.validate()
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run, name="edz-library-api", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(wait):
            raise LibraryError("EDZ Library API không khởi động trong thời gian cho phép")
        if self._start_error:
            raise LibraryError(self._start_error)
        return int(self.bound_port or 0)

    def stop(self, timeout: float = 30.0) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._request_stop)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _request_stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            self._conn = dbm.open_store(self.db_path)
            (self.root / "jobs").mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.root, 0o700)
            except OSError:
                pass
            loop.run_until_complete(self._serve())
        except BaseException as exc:  # reported through start()
            self._start_error = _short_error(exc)
            self._ready.set()
        finally:
            try:
                if self._conn is not None:
                    self._conn.close()
            except Exception:
                pass
            try:
                loop.close()
            except Exception:
                pass
            self._conn = None

    async def _serve(self) -> None:
        self._stop_event = asyncio.Event()
        self._semaphore = asyncio.Semaphore(int(self.cfg.max_downloads))
        self._server = await asyncio.start_server(
            self._handle_connection, self.cfg.host, int(self.cfg.port), limit=32768
        )
        sockets = self._server.sockets or []
        self.bound_port = int(sockets[0].getsockname()[1]) if sockets else int(self.cfg.port)
        self._ready.set()
        print(
            json.dumps(
                {"library_api": {**self.cfg.safe_summary(), "bound_port": self.bound_port}},
                ensure_ascii=False,
            ),
            flush=True,
        )
        await self._stop_event.wait()
        self._server.close()
        await self._server.wait_closed()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- database helpers (always called from the API loop thread) -------
    def _rows(self, sql: str, params: tuple = ()) -> list:
        return self._conn.execute(sql, params).fetchall()

    def _row(self, sql: str, params: tuple = ()):
        return self._conn.execute(sql, params).fetchone()

    def _execute(self, sql: str, params: tuple = ()) -> None:
        with dbm.transaction(self._conn):
            self._conn.execute(sql, params)

    def _update_job(self, job_id: str, **fields: Any) -> None:
        fields["updated_at"] = float(self.now_fn())
        names = ", ".join(f"{key}=?" for key in fields)
        self._execute(
            f"UPDATE library_jobs SET {names} WHERE job_id=?",
            (*fields.values(), job_id),
        )

    def _job(self, job_id: str):
        return self._row(
            "SELECT job_id, upload_stt, status, bytes_done, file_name, size_bytes, "
            "sha256, file_path, error, created_at, updated_at, expires_at "
            "FROM library_jobs WHERE job_id=?",
            (job_id,),
        )

    def _upload(self, upload_stt: int):
        return self._row(
            "SELECT stt, file_name, kind, size_bytes, sent_utc, message_id, chat_id, "
            "legacy_status, note FROM uploads WHERE stt=?",
            (int(upload_stt),),
        )

    def _known_sha(self, upload_stt: int) -> str:
        row = self._row(
            "SELECT sha256 FROM library_hashes WHERE upload_stt=?", (int(upload_stt),)
        )
        return str(row["sha256"]) if row is not None else ""

    def _record_hash(self, upload_stt: int, digest: str, size: int) -> None:
        self._execute(
            "INSERT INTO library_hashes(upload_stt, sha256, size_bytes, computed_at) "
            "VALUES(?,?,?,?) ON CONFLICT(upload_stt) DO UPDATE SET "
            "sha256=excluded.sha256, size_bytes=excluded.size_bytes, computed_at=excluded.computed_at",
            (int(upload_stt), digest, int(size), dbm.utc_now_str(self.now_fn())),
        )

    # -- catalogue -------------------------------------------------------
    def _search(self, query: str, brand: str, limit: int, offset: int) -> dict[str, Any]:
        where = ["lower(file_name) LIKE '%.edz'"]
        args: list[Any] = []
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("file_name LIKE ? ESCAPE '\\' COLLATE NOCASE")
            args.append("%" + escaped + "%")
        if brand:
            # v1: brand is only a hint from the source note (the EDZ file name
            # carries the part code, not a full manufacturer name).
            escaped = brand.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("note LIKE ? ESCAPE '\\' COLLATE NOCASE")
            args.append("%" + escaped + "%")
        clause = " AND ".join(where)
        total = int(self._row(f"SELECT COUNT(*) AS n FROM uploads WHERE {clause}", tuple(args))["n"])
        rows = self._rows(
            "SELECT stt, file_name, size_bytes, sent_utc, message_id, chat_id, "
            "legacy_status, note FROM uploads WHERE " + clause +
            " ORDER BY file_name COLLATE NOCASE, stt LIMIT ? OFFSET ?",
            tuple(args) + (int(limit), int(offset)),
        )
        return {
            "items": [self._public_item(row) for row in rows],
            "total": total,
            "limit": int(limit),
            "offset": int(offset),
        }

    def _public_item(self, row) -> dict[str, Any]:
        upload_stt = int(row["stt"])
        return {
            "artifact_id": f"u{upload_stt}",
            "sha256": self._known_sha(upload_stt),
            "file_name": row["file_name"],
            "size_bytes": int(row["size_bytes"]),
            "brand": "",
            "part_number": "",
            "validation": row["legacy_status"] or "",
            "origin": "EDZ Lite",
            "created_at": row["sent_utc"],
            "updated_at": row["sent_utc"],
        }

    def _artifact(self, artifact_id: str) -> dict[str, Any] | None:
        match = _ARTIFACT_ID.fullmatch(artifact_id)
        if not match:
            return None
        row = self._upload(int(match.group(1)))
        if row is None:
            return None
        return self._public_item(row)

    def _resolve_artifact(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        artifact_id = str(payload.get("artifact_id", "")).strip()
        if artifact_id:
            return self._artifact(artifact_id)
        sha = str(payload.get("sha256", "")).strip().lower()
        if _SHA256.fullmatch(sha):
            row = self._row(
                "SELECT upload_stt FROM library_hashes WHERE sha256=? LIMIT 1", (sha,)
            )
            if row is None:
                row = self._row(
                    "SELECT upload_stt FROM output_parts WHERE sha256=? "
                    "AND upload_stt IS NOT NULL LIMIT 1",
                    (sha,),
                )
            if row is not None:
                return self._artifact(f"u{int(row['upload_stt'])}")
        return None

    # -- download jobs ---------------------------------------------------
    def _create_job(self, artifact: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        upload_stt = int(str(artifact["artifact_id"])[1:])
        now = float(self.now_fn())
        active = self._row(
            "SELECT job_id, upload_stt, status, bytes_done, file_name, size_bytes, "
            "sha256, file_path, error, created_at, updated_at, expires_at "
            "FROM library_jobs WHERE upload_stt=? AND status IN ('queued','downloading','ready') "
            "ORDER BY created_at DESC LIMIT 1",
            (upload_stt,),
        )
        if active is not None:
            if active["status"] != "ready":
                return dict(active), False
            cached = Path(str(active["file_path"] or ""))
            if cached.is_file() and cached.stat().st_size == int(active["size_bytes"]):
                return dict(active), False
            self._execute(
                "UPDATE library_jobs SET status='failed', "
                "error='Verified cache missing or size mismatch', updated_at=? WHERE job_id=?",
                (now, active["job_id"]),
            )

        job_id = uuid.uuid4().hex
        self._execute(
            "INSERT INTO library_jobs(job_id, upload_stt, status, bytes_done, file_name, "
            "size_bytes, sha256, file_path, error, created_at, updated_at, expires_at) "
            "VALUES(?,?, 'queued', 0, ?, ?, '', NULL, NULL, ?, ?, ?)",
            (
                job_id,
                upload_stt,
                artifact["file_name"],
                int(artifact["size_bytes"]),
                now,
                now,
                now + float(self.cfg.job_hours) * 3600.0,
            ),
        )
        return dict(self._job(job_id)), True

    async def _download_job(self, job_id: str) -> None:
        assert self._semaphore is not None
        async with self._semaphore:
            row = self._job(job_id)
            if row is None or row["status"] not in ("queued", "downloading"):
                return
            source = self._upload(int(row["upload_stt"]))
            if source is None:
                self._update_job(job_id, status="failed", error="Không tìm thấy dòng Uploads")
                return
            folder = self.root / "jobs" / job_id
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                file_name = safe_basename(source["file_name"])
            except ValueError:
                file_name = f"edz-{job_id}.edz"
            final = folder / file_name
            expected_size = int(source["size_bytes"])
            try:
                free = shutil.disk_usage(self.root).free
                if free < expected_size + int(self.cfg.disk_reserve_bytes):
                    raise OSError("Không đủ dung lượng trống cho EDZ tải về")
                self._update_job(job_id, status="downloading")
                got = await asyncio.to_thread(
                    self.transport.download_document,
                    int(source["chat_id"]),
                    int(source["message_id"]),
                    final,
                )
                if not final.is_file():
                    raise OSError("Telegram không trả về tệp đã tải")
                size = final.stat().st_size
                if size != expected_size or (got is not None and int(got) != expected_size):
                    raise ValueError(
                        f"Kích thước tải về không khớp Uploads: mong đợi {expected_size}, nhận {size}"
                    )
                digest = await asyncio.to_thread(sha256_file, final)
                expected_sha = self._known_sha(int(row["upload_stt"]))
                if expected_sha and digest.lower() != expected_sha.lower():
                    raise ValueError("SHA-256 tải về không khớp bản ghi đã biết")
                current = self._job(job_id)
                if current is None or current["status"] == "cancelled":
                    final.unlink(missing_ok=True)
                    return
                self._record_hash(int(row["upload_stt"]), digest, size)
                self._update_job(
                    job_id,
                    status="ready",
                    bytes_done=size,
                    sha256=digest,
                    file_path=str(final),
                    error=None,
                )
                print(
                    json.dumps(
                        {"library_download": {"job_id": job_id, "file_name": file_name,
                                              "size_bytes": size, "status": "ready"}},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            except BaseException as exc:
                final.unlink(missing_ok=True)
                if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                    raise
                self._update_job(job_id, status="failed", error=_short_error(exc))
                print(
                    json.dumps(
                        {"library_download": {"job_id": job_id, "status": "failed",
                                              "error": _short_error(exc)}},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )

    def _cleanup_expired(self) -> None:
        now = float(self.now_fn())
        rows = self._rows(
            "SELECT job_id, file_path FROM library_jobs WHERE expires_at < ? "
            "AND status NOT IN ('queued','downloading')",
            (now - JOB_EXPIRED_GRACE,),
        )
        for row in rows:
            job_id = str(row["job_id"])
            task = self._tasks.get(job_id)
            if task is not None and not task.done():
                continue
            path = Path(str(row["file_path"] or ""))
            if path.is_file() and (self.root / "jobs" / job_id).resolve() in path.resolve().parents:
                path.unlink(missing_ok=True)
            shutil.rmtree(self.root / "jobs" / job_id, ignore_errors=True)
            self._execute("DELETE FROM library_jobs WHERE job_id=?", (job_id,))

    # -- HTTP ------------------------------------------------------------
    async def _handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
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
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if not line:
                    continue
                if ":" not in line:
                    await self._send_json(writer, 400, {"error": "bad_header"})
                    return
                key, value = line.split(":", 1)
                headers[key.strip().lower()] = value.strip()

            supplied = headers.get("authorization", "")
            expected = "Bearer " + self.cfg.token
            if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
                await self._send_json(writer, 401, {"error": "unauthorized"})
                return

            body = b""
            if method == "POST":
                try:
                    length = int(headers.get("content-length", "0"))
                except ValueError:
                    length = -1
                if length < 0 or length > MAX_BODY_BYTES:
                    await self._send_json(writer, 413, {"error": "invalid_body_size"})
                    return
                body = (
                    await asyncio.wait_for(reader.readexactly(length), timeout=10)
                    if length
                    else b""
                )
            await self._route(method, target, headers, body, writer)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            await self._send_json(writer, 400, {"error": "incomplete_request"})
        except asyncio.TimeoutError:
            await self._send_json(writer, 408, {"error": "request_timeout"})
        except ConnectionError:
            pass
        except Exception as exc:
            print(
                json.dumps({"library_api_error": _short_error(exc)}, ensure_ascii=False),
                flush=True,
            )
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

    async def _route(self, method: str, raw_target: str, headers: dict, body: bytes, writer) -> None:
        parsed = urllib.parse.urlsplit(raw_target)
        path = parsed.path.rstrip("/") or "/"
        if path.startswith("/edz-library/"):
            path = path[len("/edz-library"):]
        elif path == "/edz-library":
            path = "/"
        self._cleanup_expired()
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        if method == "GET" and path == "/api/v1/health":
            await self._send_json(
                writer,
                200,
                {"ok": True, "service": "oumijia-edz-library", "api_version": 1,
                 "backend": "edz-lite"},
            )
            return

        if method == "GET" and path == "/api/v1/edz":
            q = query.get("q", query.get("query", [""]))[0].strip()[:120]
            brand = query.get("brand", [""])[0].strip()[:100]
            limit = self._bounded_int(query.get("limit", ["30"])[0], 30, 1, 100)
            offset = self._bounded_int(query.get("offset", ["0"])[0], 0, 0, 1_000_000)
            await self._send_json(writer, 200, self._search(q, brand, limit, offset))
            return

        prefix = "/api/v1/edz/"
        if method == "GET" and path.startswith(prefix):
            artifact = self._artifact(path[len(prefix):])
            if artifact is None:
                await self._send_json(writer, 404, {"error": "edz_not_found"})
                return
            await self._send_json(writer, 200, {"item": artifact})
            return

        if method == "POST" and path == "/api/v1/downloads":
            try:
                payload = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                await self._send_json(writer, 400, {"error": "invalid_json"})
                return
            artifact = self._resolve_artifact(payload)
            if artifact is None:
                await self._send_json(writer, 404, {"error": "edz_not_found_or_not_downloadable"})
                return
            job, created = self._create_job(artifact)
            if created:
                self._tasks[job["job_id"]] = asyncio.create_task(
                    self._download_job(job["job_id"])
                )
            await self._send_json(writer, 202, self._public_job(job))
            return

        if method == "GET" and path.startswith("/api/v1/downloads/"):
            tail = path[len("/api/v1/downloads/"):]
            if tail.endswith("/content"):
                await self._send_download_content(tail[: -len("/content")], headers, writer)
                return
            if not _JOB_ID.fullmatch(tail):
                await self._send_json(writer, 400, {"error": "invalid_job_id"})
                return
            row = self._job(tail)
            if row is None:
                await self._send_json(writer, 404, {"error": "job_not_found"})
                return
            if float(row["expires_at"]) < float(self.now_fn()):
                await self._send_json(writer, 410, {"error": "job_expired"})
                return
            await self._send_json(writer, 200, self._public_job(dict(row)))
            return

        if method == "DELETE" and path.startswith("/api/v1/downloads/"):
            job_id = path[len("/api/v1/downloads/"):]
            if not _JOB_ID.fullmatch(job_id):
                await self._send_json(writer, 400, {"error": "invalid_job_id"})
                return
            row = self._job(job_id)
            if row is None:
                await self._send_json(writer, 404, {"error": "job_not_found"})
                return
            task = self._tasks.get(job_id)
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            shutil.rmtree(self.root / "jobs" / job_id, ignore_errors=True)
            self._execute(
                "UPDATE library_jobs SET status='cancelled', error=NULL, file_path=NULL, "
                "updated_at=? WHERE job_id=?",
                (float(self.now_fn()), job_id),
            )
            await self._send_json(writer, 200, {"job_id": job_id, "status": "cancelled"})
            return

        await self._send_json(writer, 404, {"error": "not_found"})

    @staticmethod
    def _public_job(row: dict[str, Any]) -> dict[str, Any]:
        upload_stt = row.get("upload_stt")
        return {
            "job_id": row.get("job_id"),
            "artifact_id": f"u{int(upload_stt)}" if upload_stt is not None else "",
            "sha256": row.get("sha256") or "",
            "file_name": row.get("file_name"),
            "size_bytes": int(row.get("size_bytes") or 0),
            "status": row.get("status"),
            "bytes_done": int(row.get("bytes_done") or 0),
            "error": row.get("error"),
        }

    async def _send_download_content(self, job_id: str, headers: dict, writer) -> None:
        if not _JOB_ID.fullmatch(job_id):
            await self._send_json(writer, 400, {"error": "invalid_job_id"})
            return
        row = self._job(job_id)
        if row is None:
            await self._send_json(writer, 404, {"error": "job_not_found"})
            return
        if float(row["expires_at"]) < float(self.now_fn()):
            await self._send_json(writer, 410, {"error": "job_expired"})
            return
        if row["status"] != "ready" or not row["file_path"]:
            await self._send_json(writer, 409, {"error": "download_not_ready", "status": row["status"]})
            return
        path = Path(str(row["file_path"])).resolve()
        if (self.root / "jobs" / job_id).resolve() not in path.parents or not path.is_file():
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
        try:
            name = safe_basename(row["file_name"])
        except ValueError:
            name = "edz-download.edz"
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
    def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
        try:
            return max(minimum, min(maximum, int(value)))
        except (TypeError, ValueError):
            return default

    @staticmethod
    async def _send_json(writer, status: int, payload: dict[str, Any]) -> None:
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
