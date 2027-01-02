"""Live Telethon transport (only used after explicit ``--live`` approval).

Safety notes:
  * credentials are read from environment variables at runtime and never
    printed or written to SQLite/logs;
  * the default reader session is a dedicated Telethon user session.  The
    optional sender pool (``TG_SENDER_n_SESSION`` / ``TG_SENDER_n_TOKEN``) may
    reuse the four production publisher bot sessions, which only ever send;
  * FloodWait is always respected (raised as a transient error carrying
    ``retry_after``) and send timeouts are reported as ambiguous so the
    processor checks the destination channel before any resend.
"""
from __future__ import annotations

import asyncio
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .names import normalize_name
from .transport import (
    AmbiguousSendError,
    PermanentTransportError,
    ScanBatch,
    ScanMessage,
    SentMessage,
    TransientTransportError,
)

# Telegram RPC errors that describe a permanently invalid document/file.
_PERMANENT_FILE_ERRORS = {
    "FilePartsInvalidError",
    "FileIdInvalidError",
    "MediaInvalidError",
    "FileMimeTypeInvalidError",
    "DocumentInvalidError",
    "MediaEmptyError",
}
_UTC_FMT = "%Y-%m-%d %H:%M:%S"


def _utc_text(dt: Any) -> str:
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime(_UTC_FMT)
    return datetime.now(timezone.utc).strftime(_UTC_FMT)


def _document_filename(message: Any) -> str | None:
    doc = getattr(message, "document", None)
    if doc is None:
        return None
    for attr in getattr(doc, "attributes", []) or []:
        name = type(attr).__name__
        if name == "DocumentAttributeFilename":
            value = getattr(attr, "file_name", None)
            if value:
                return str(value)
    file_obj = getattr(message, "file", None)
    name = getattr(file_obj, "name", None) if file_obj is not None else None
    return str(name) if name else None


def _flood_seconds(exc: BaseException) -> float | None:
    if type(exc).__name__ == "FloodWaitError":
        return float(getattr(exc, "seconds", 1) or 1)
    return None


def _is_timeout_or_connection(exc: BaseException) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError)):
        return True
    name = type(exc).__name__
    return any(tag in name for tag in ("TimedOut", "Timeout", "Connection", "Disconnected", "ServerError"))


class TelethonTransport:
    def __init__(
        self,
        *,
        api_id: int,
        api_hash: str,
        session_path: str | Path,
        bot_token: str | None = None,
        flood_sleep_threshold: int = 0,
        send_timeout: float = 1800.0,
        download_timeout: float = 6 * 3600.0,
    ) -> None:
        try:
            from telethon import TelegramClient  # lazy import
        except Exception as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("Telethon is not installed in this environment") from exc
        self._bot_token = (bot_token or "").strip() or None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="edz-lite-telethon", daemon=True)
        self._thread.start()
        self._client = TelegramClient(
            str(session_path), int(api_id), str(api_hash),
            flood_sleep_threshold=int(flood_sleep_threshold),
        )
        self.send_timeout = float(send_timeout)
        self.download_timeout = float(download_timeout)
        self._entities: dict[int, Any] = {}
        self._call(self._connect())

    @classmethod
    def from_env(cls, *, session_path: str | Path | None = None) -> "TelethonTransport":
        api_id = os.environ.get("TG_API_ID", "").strip()
        api_hash = os.environ.get("TG_API_HASH", "").strip()
        session = session_path or os.environ.get("TG_SESSION", "").strip()
        missing = []
        if not api_id:
            missing.append("TG_API_ID")
        if not api_hash:
            missing.append("TG_API_HASH")
        if not session:
            missing.append("TG_SESSION")
        if missing:
            raise RuntimeError("Thiếu biến môi trường: " + ", ".join(missing))
        try:
            api_id_int = int(api_id)
        except ValueError as exc:
            raise RuntimeError("TG_API_ID phải là số nguyên") from exc
        return cls(api_id=api_id_int, api_hash=api_hash, session_path=session)

    async def _connect(self) -> None:
        if self._bot_token:
            await self._client.start(bot_token=self._bot_token)
        else:
            await self._client.connect()
        if not await self._client.is_user_authorized():
            await self._client.disconnect()
            raise RuntimeError(
                "Telethon session chưa được đăng nhập. Hãy tạo session riêng cho edz-lite "
                "(không dùng session production) trước khi chạy --live."
            )
        if self._bot_token:
            me = await self._client.get_me()
            if me is None or not getattr(me, "bot", False):
                await self._client.disconnect()
                raise RuntimeError("Session gửi phải là tài khoản bot đã được cấp quyền đăng kênh đích.")

    def identity(self) -> dict[str, Any]:
        """Return non-secret identity details for preflight logging."""
        return self._call(self._identity())

    async def _identity(self) -> dict[str, Any]:
        me = await self._client.get_me()
        return {
            "id": int(getattr(me, "id", 0) or 0),
            "username": getattr(me, "username", None),
            "bot": bool(getattr(me, "bot", False)),
        }

    def check_chat(self, chat_id: int) -> dict[str, Any]:
        """Resolve a chat and return non-secret details (no message is sent)."""
        return self._call(self._check_chat(int(chat_id)))

    async def _check_chat(self, chat_id: int) -> dict[str, Any]:
        entity = await self._entity(chat_id)
        return {
            "chat_id": int(chat_id),
            "title": getattr(entity, "title", None) or getattr(entity, "first_name", None),
        }

    def _call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    async def _entity(self, chat_id: int):
        if chat_id not in self._entities:
            self._entities[chat_id] = await self._client.get_entity(int(chat_id))
        return self._entities[chat_id]

    def close(self) -> None:
        try:
            self._call(self._client.disconnect())
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)

    def __enter__(self) -> "TelethonTransport":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- operations ------------------------------------------------------
    def download_document(self, chat_id: int, message_id: int, dest_path: Path) -> int:
        return self._call(self._download(chat_id, message_id, Path(dest_path)))

    async def _download(self, chat_id: int, message_id: int, dest_path: Path) -> int:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        partial = dest_path.with_name(dest_path.name + ".partial")
        try:
            entity = await self._entity(chat_id)
            msg = await self._client.get_messages(entity, ids=int(message_id))
            if msg is None or getattr(msg, "document", None) is None:
                raise PermanentTransportError(
                    f"Không có document trong message {chat_id}/{message_id}"
                )
            result = await asyncio.wait_for(
                self._client.download_media(msg, file=str(partial)),
                timeout=self.download_timeout,
            )
            if not result or not partial.exists():
                raise PermanentTransportError(
                    f"Tải file thất bại cho message {chat_id}/{message_id}"
                )
            partial.replace(dest_path)
            return dest_path.stat().st_size
        except TransientTransportError:
            partial.unlink(missing_ok=True)
            raise
        except PermanentTransportError:
            partial.unlink(missing_ok=True)
            raise
        except Exception as exc:
            partial.unlink(missing_ok=True)
            seconds = _flood_seconds(exc)
            if seconds is not None:
                raise TransientTransportError(
                    f"FloodWait {seconds:.0f}s khi tải {chat_id}/{message_id}", retry_after=seconds
                ) from exc
            name = type(exc).__name__
            if name in ("FileReferenceExpiredError", "FileReferenceEmptyError"):
                raise TransientTransportError(
                    f"File reference hết hạn ({chat_id}/{message_id})", retry_after=0
                ) from exc
            if name in _PERMANENT_FILE_ERRORS:
                raise PermanentTransportError(
                    f"Telegram từ chối vĩnh viễn khi tải ({name}): {str(exc)[:500]}"
                ) from exc
            if _is_timeout_or_connection(exc):
                raise TransientTransportError(
                    f"Lỗi mạng/timeout khi tải {chat_id}/{message_id}: {name}: {str(exc)[:300]}"
                ) from exc
            raise TransientTransportError(
                f"Lỗi tải {chat_id}/{message_id}: {name}: {str(exc)[:300]}"
            ) from exc

    def send_document(self, chat_id: int, path: Path, file_name: str, caption: str = "") -> SentMessage:
        return self._call(self._send(chat_id, Path(path), file_name, caption))

    async def _send(self, chat_id: int, path: Path, file_name: str, caption: str) -> SentMessage:
        from telethon.tl.types import DocumentAttributeFilename

        try:
            entity = await self._entity(chat_id)
        except Exception as exc:
            seconds = _flood_seconds(exc)
            if seconds is not None:
                raise TransientTransportError(
                    f"FloodWait {seconds:.0f}s", retry_after=seconds
                ) from exc
            if _is_timeout_or_connection(exc):
                raise TransientTransportError(f"Lỗi mạng khi resolve kênh đích: {exc}") from exc
            raise TransientTransportError(f"Không resolve được kênh đích: {type(exc).__name__}") from exc
        try:
            sent = await asyncio.wait_for(
                self._client.send_file(
                    entity,
                    str(path),
                    caption=caption or None,
                    parse_mode=None,
                    force_document=True,
                    attributes=[DocumentAttributeFilename(file_name)],
                ),
                timeout=self.send_timeout,
            )
            return SentMessage(message_id=int(sent.id), sent_utc=_utc_text(getattr(sent, "date", None)))
        except Exception as exc:
            name = type(exc).__name__
            seconds = _flood_seconds(exc)
            if seconds is not None:
                raise TransientTransportError(
                    f"FloodWait {seconds:.0f}s khi gửi {file_name}", retry_after=seconds
                ) from exc
            if name in ("FilePart0MissingError", "FilePartMissingError"):
                # Transient upload glitch: Telegram did not keep one of the
                # uploaded file parts (part 0 has its own class; other parts
                # arrive as the generic FilePartMissingError). Self-healing
                # retry (retry_after set) so the processor re-uploads instead
                # of exhausting a unit into the paused state over one part.
                raise TransientTransportError(
                    f"Telegram thiếu part khi gửi {file_name}: {str(exc)[:200]}; sẽ upload lại",
                    retry_after=5,
                ) from exc
            if name in _PERMANENT_FILE_ERRORS:
                raise PermanentTransportError(f"{name}: {str(exc)[:500]}") from exc
            if _is_timeout_or_connection(exc):
                # The request may have reached Telegram: reconcile before resending.
                raise AmbiguousSendError(f"Timeout/mất kết nối khi gửi {file_name}: {name}") from exc
            if "RPCError" in [c.__name__ for c in type(exc).__mro__]:
                # Telegram answered with a rejection: definitely not delivered.
                raise TransientTransportError(f"RPCError khi gửi {file_name}: {name}: {str(exc)[:300]}") from exc
            raise AmbiguousSendError(f"Kết quả gửi {file_name} mơ hồ: {name}: {str(exc)[:300]}") from exc

    def find_message_by_filename(self, chat_id: int, file_name: str, *, limit: int = 100) -> int | None:
        return self._call(self._find(chat_id, file_name, int(limit)))

    async def _find(self, chat_id: int, file_name: str, limit: int) -> int | None:
        norm = normalize_name(file_name)
        try:
            entity = await self._entity(chat_id)
            async for msg in self._client.iter_messages(entity, limit=limit):
                doc_name = _document_filename(msg)
                if doc_name and normalize_name(doc_name) == norm:
                    return int(msg.id)
            return None
        except Exception as exc:
            seconds = _flood_seconds(exc)
            if seconds is not None:
                raise TransientTransportError(
                    f"FloodWait {seconds:.0f}s khi kiểm tra kênh đích", retry_after=seconds
                ) from exc
            raise TransientTransportError(
                f"Không kiểm tra được kênh đích: {type(exc).__name__}: {str(exc)[:300]}"
            ) from exc

    def scan_messages(self, chat_id: int, *, min_message_id: int) -> ScanBatch:
        return self._call(self._scan(chat_id, int(min_message_id)))

    async def _scan(self, chat_id: int, min_message_id: int) -> ScanBatch:
        result: list[ScanMessage] = []
        max_id = int(min_message_id)
        try:
            entity = await self._entity(chat_id)
            async for msg in self._client.iter_messages(
                entity, min_id=int(min_message_id), reverse=True
            ):
                mid = int(msg.id)
                if mid > max_id:
                    max_id = mid
                doc = getattr(msg, "document", None)
                if doc is None:
                    continue
                size = int(getattr(doc, "size", 0) or 0)
                result.append(
                    ScanMessage(
                        message_id=mid,
                        file_name=_document_filename(msg),
                        size_bytes=size,
                        sent_utc=_utc_text(getattr(msg, "date", None)),
                    )
                )
            return ScanBatch(messages=result, max_message_id=max_id)
        except Exception as exc:
            seconds = _flood_seconds(exc)
            if seconds is not None:
                raise TransientTransportError(
                    f"FloodWait {seconds:.0f}s khi quét chat {chat_id}", retry_after=seconds
                ) from exc
            if _is_timeout_or_connection(exc):
                raise TransientTransportError(
                    f"Lỗi mạng khi quét chat {chat_id}: {type(exc).__name__}"
                ) from exc
            raise


def authorize_interactive(session_path: str | Path, *, api_id: int, api_hash: str) -> None:
    """Interactive Telethon login helper for a NEW dedicated session file."""
    from telethon import TelegramClient

    async def _run() -> None:
        client = TelegramClient(str(session_path), int(api_id), str(api_hash))
        await client.start()
        me = await client.get_me()
        print(f"Session authorized for user id {getattr(me, 'id', '?')}; file: {session_path}")
        await client.disconnect()

    asyncio.run(_run())
