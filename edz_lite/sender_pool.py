"""Pool of sender transports (4 publisher bots) plus one reader transport.

The reader (the dedicated user session) handles downloads, source scans and
destination lookups.  Sends are checked out from a thread-safe pool so up to
``N`` parts can be uploaded concurrently without sharing a Telethon client or
its asyncio loop across threads.
"""
from __future__ import annotations

import os
import queue
import time
from pathlib import Path
from typing import Any

from .transport import ScanBatch, SentMessage, TransientTransportError


class SenderPoolTransport:
    # The pool applies ``send_delay`` per sender lane inside the worker
    # thread, so the processor must not sleep between posts itself.
    paces_sends = True

    def __init__(self, *, reader: Any, senders: list[Any], send_delay: float = 0.0) -> None:
        if not senders:
            raise ValueError("SenderPoolTransport cần ít nhất một sender")
        self.reader = reader
        self._senders = list(senders)
        self._free: queue.Queue[Any] = queue.Queue()
        for sender in self._senders:
            self._free.put(sender)
        self.send_delay = float(send_delay or 0.0)
        self._closed = False

    @property
    def senders(self) -> list[Any]:
        return list(self._senders)

    # -- reader operations ----------------------------------------------
    def download_document(self, chat_id: int, message_id: int, dest_path: Path) -> int:
        return self.reader.download_document(chat_id, message_id, dest_path)

    def find_message_by_filename(self, chat_id: int, file_name: str, *, limit: int = 100) -> int | None:
        return self.reader.find_message_by_filename(chat_id, file_name, limit=limit)

    def scan_messages(self, chat_id: int, *, min_message_id: int) -> ScanBatch:
        return self.reader.scan_messages(chat_id, min_message_id=min_message_id)

    # -- pooled sends ----------------------------------------------------
    def send_document(self, chat_id: int, path: Path, file_name: str, caption: str = "") -> SentMessage:
        if self._closed:
            raise TransientTransportError("Sender pool đã đóng")
        sender = self._free.get()
        try:
            return sender.send_document(chat_id, path, file_name, caption)
        finally:
            # Pace each bot/lane independently before it becomes available again.
            if self.send_delay > 0:
                time.sleep(self.send_delay)
            self._free.put(sender)

    def close(self) -> None:
        self._closed = True
        for sender in self._senders:
            try:
                sender.close()
            except Exception:
                pass
        try:
            self.reader.close()
        except Exception:
            pass


def _sender_specs_from_env() -> list[tuple[str, str]]:
    raw_count = os.environ.get("TG_SENDER_COUNT", "").strip()
    if not raw_count:
        return []
    try:
        count = int(raw_count)
    except ValueError as exc:
        raise RuntimeError("TG_SENDER_COUNT phải là số nguyên") from exc
    if count <= 0:
        return []
    specs: list[tuple[str, str]] = []
    for slot in range(1, count + 1):
        session = os.environ.get(f"TG_SENDER_{slot}_SESSION", "").strip()
        token = os.environ.get(f"TG_SENDER_{slot}_TOKEN", "").strip()
        if not session:
            raise RuntimeError(f"Thiếu TG_SENDER_{slot}_SESSION")
        if not token:
            raise RuntimeError(f"Thiếu TG_SENDER_{slot}_TOKEN")
        specs.append((session, token))
    return specs


def build_transport_from_env(*, send_delay: float = 0.0, include_senders: bool = True):
    """Build the live transport from environment variables.

    With no ``TG_SENDER_COUNT`` (or 0) this returns the single dedicated
    user-session ``TelethonTransport`` exactly as before.  With senders
    configured it returns a :class:`SenderPoolTransport`.
    """
    from .telethon_transport import TelethonTransport

    reader = TelethonTransport.from_env()
    if not include_senders:
        return reader
    senders: list[TelethonTransport] = []
    try:
        specs = _sender_specs_from_env()
        if not specs:
            return reader
        api_id_raw = os.environ.get("TG_SENDER_API_ID", "").strip() or os.environ.get("TG_API_ID", "").strip()
        api_hash = os.environ.get("TG_SENDER_API_HASH", "").strip() or os.environ.get("TG_API_HASH", "").strip()
        if not api_id_raw or not api_hash:
            raise RuntimeError("Thiếu TG_SENDER_API_ID/TG_API_ID hoặc TG_SENDER_API_HASH/TG_API_HASH cho sender bots")
        try:
            api_id = int(api_id_raw)
        except ValueError as exc:
            raise RuntimeError("TG_SENDER_API_ID/TG_API_ID phải là số nguyên") from exc
        for slot, (session, token) in enumerate(specs, 1):
            if not Path(session).is_file():
                raise RuntimeError(f"Không tìm thấy session gửi slot {slot}: {session}")
            senders.append(
                TelethonTransport(
                    api_id=api_id,
                    api_hash=api_hash,
                    session_path=session,
                    bot_token=token,
                )
            )
    except Exception:
        for sender in senders:
            try:
                sender.close()
            except Exception:
                pass
        reader.close()
        raise
    return SenderPoolTransport(reader=reader, senders=senders, send_delay=send_delay)
