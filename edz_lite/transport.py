"""Transport interface shared by live Telegram and offline test doubles.

Errors are classified explicitly:
  * ``TransientTransportError`` - network, timeout, FloodWait, expired file
    reference: retry with backoff, never write to Errors.
  * ``PermanentTransportError`` - Telegram permanently rejects the document:
    write a severe Errors row and delete the failed part.
  * ``AmbiguousSendError`` - outcome of a send is unknown: the destination
    channel must be checked for the filename before anything else happens.
"""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .names import normalize_name


class TransportError(Exception):
    transient = True

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class TransientTransportError(TransportError):
    transient = True


class PermanentTransportError(TransportError):
    transient = False


class AmbiguousSendError(TransientTransportError):
    """Send request timed out / connection dropped after it may have landed."""


@dataclass
class SentMessage:
    message_id: int
    sent_utc: str | None = None


@dataclass
class ScanMessage:
    message_id: int
    file_name: str | None = None
    size_bytes: int = 0
    sent_utc: str | None = None


@dataclass
class ScanBatch:
    messages: list[ScanMessage] = field(default_factory=list)
    max_message_id: int = 0


class Transport(Protocol):
    def download_document(self, chat_id: int, message_id: int, dest_path: Path) -> int:
        ...

    def send_document(self, chat_id: int, path: Path, file_name: str, caption: str = "") -> SentMessage:
        ...

    def find_message_by_filename(self, chat_id: int, file_name: str, *, limit: int = 100) -> int | None:
        ...

    def scan_messages(self, chat_id: int, *, min_message_id: int) -> ScanBatch:
        ...


class FakeTransport:
    """Deterministic in-memory/disk transport for dry-runs and pytest.

    ``files`` maps ``(chat_id, message_id)`` to local fixture files.  Sends are
    copied into an internal sandbox directory and recorded so tests can assert
    exactly what would have been posted.
    """

    def __init__(
        self,
        *,
        files: dict[tuple[int, int], Path] | None = None,
        sandbox: Path | None = None,
        now_fn=None,
        scan_data: dict[int, list[ScanMessage]] | None = None,
    ) -> None:
        self.files: dict[tuple[int, int], Path] = dict(files or {})
        self.sandbox = Path(sandbox) if sandbox else None
        self.now_fn = now_fn
        self.scan_data: dict[int, list[ScanMessage]] = {k: list(v) for k, v in (scan_data or {}).items()}
        self.download_actions: dict[tuple[int, int], list[Any]] = {}
        self.download_calls: list[tuple[int, int]] = []
        self.send_actions: list[Any] = []
        self.send_calls: list[dict[str, Any]] = []
        self.find_actions: list[Any] = []
        self.find_calls: list[tuple[int, str]] = []
        self.sent: list[dict[str, Any]] = []
        self.scan_calls: list[tuple[int, int]] = []
        self.scan_failures: dict[int, Any] = {}
        self._next_message_id = 900_000

    # -- downloads -------------------------------------------------------
    def download_document(self, chat_id: int, message_id: int, dest_path: Path) -> int:
        self.download_calls.append((chat_id, message_id))
        actions = self.download_actions.get((chat_id, message_id))
        if actions:
            action = actions.pop(0)
            if isinstance(action, BaseException):
                raise action
        source = self.files.get((chat_id, message_id))
        if source is None:
            raise PermanentTransportError(f"Source document not available: {chat_id}/{message_id}")
        source = Path(source)
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        partial = dest_path.with_name(dest_path.name + ".partial")
        shutil.copyfile(source, partial)
        partial.replace(dest_path)
        return dest_path.stat().st_size

    # -- destination posting --------------------------------------------
    def send_document(self, chat_id: int, path: Path, file_name: str, caption: str = "") -> SentMessage:
        self.send_calls.append({"chat_id": chat_id, "path": str(path), "file_name": file_name, "caption": caption})
        action: Any = self.send_actions.pop(0) if self.send_actions else "ok"
        if isinstance(action, tuple) and action and action[0] == "ambiguous_delivered":
            self._deliver(chat_id, Path(path), file_name, caption)
            raise action[1]
        if isinstance(action, BaseException):
            raise action
        if action == "ok":
            return self._deliver(chat_id, Path(path), file_name, caption)
        raise AssertionError(f"Unknown fake send action: {action!r}")

    def _deliver(self, chat_id: int, path: Path, file_name: str, caption: str) -> SentMessage:
        size = path.stat().st_size
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if size <= 32 * 1024 * 1024 else ""
        self._next_message_id += 1
        message_id = self._next_message_id
        stored_path = None
        if self.sandbox is not None:
            target_dir = self.sandbox / str(chat_id)
            target_dir.mkdir(parents=True, exist_ok=True)
            stored_path = target_dir / f"{message_id}_{file_name}"
            shutil.copyfile(path, stored_path)
        sent_utc = self.now_fn() if self.now_fn else None
        record = {
            "chat_id": int(chat_id),
            "message_id": message_id,
            "file_name": file_name,
            "name_norm": normalize_name(file_name),
            "size_bytes": size,
            "sha256": digest,
            "caption": caption,
            "sent_utc": sent_utc,
            "stored_path": str(stored_path) if stored_path else None,
        }
        self.sent.append(record)
        return SentMessage(message_id=message_id, sent_utc=sent_utc)

    def find_message_by_filename(self, chat_id: int, file_name: str, *, limit: int = 100) -> int | None:
        self.find_calls.append((int(chat_id), file_name))
        if self.find_actions:
            action = self.find_actions.pop(0)
            if isinstance(action, BaseException):
                raise action
            if isinstance(action, int):
                return action
        norm = normalize_name(file_name)
        for record in reversed(self.sent):
            if int(record["chat_id"]) == int(chat_id) and record["name_norm"] == norm:
                return int(record["message_id"])
        return None

    # -- monthly scan ----------------------------------------------------
    def scan_messages(self, chat_id: int, *, min_message_id: int) -> ScanBatch:
        self.scan_calls.append((int(chat_id), int(min_message_id)))
        if chat_id in self.scan_failures:
            action = self.scan_failures.pop(chat_id)
            if isinstance(action, BaseException):
                raise action
        items = [m for m in self.scan_data.get(int(chat_id), []) if int(m.message_id) > int(min_message_id)]
        items.sort(key=lambda m: m.message_id)
        max_id = max([int(min_message_id)] + [int(m.message_id) for m in items])
        return ScanBatch(messages=items, max_message_id=max_id)
