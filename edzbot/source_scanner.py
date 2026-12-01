"""Read-only source intake, isolated from the legacy Telegram worker.

The adapter must deliver all visible messages in ascending ID order, bounded by
a captured highwater. Live events only wake the scanner; they never move cursors.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

from .state_v2 import StateError, StateV2

LOG = logging.getLogger(__name__)
VOLUME = re.compile(r".+\.7z\.(\d{3,})$", re.IGNORECASE)


@dataclass(frozen=True)
class ScanResult:
    chat_id: int
    scanned: int
    files: int
    complete: bool


class ScanCooldown(StateError):
    pass


class SourceScanner:
    def __init__(self, db: StateV2, client, *, page_size: int = 100, clock=time.time):
        if not 1 <= page_size <= 1000:
            raise ValueError("Invalid page size")
        self.db, self.client = db, client
        self.page_size, self.clock = page_size, clock
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()

    def notify(self):
        """Signal catch-up, without trusting event order or changing checkpoint."""
        self._wake.set()

    def _cooldown(self):
        row = self.db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
        return float(row[0]) if row else 0.0

    def _record_error(self, chat_id, exc):
        # Never log raw Telegram payloads or exception strings containing credentials.
        with self.db.tx():
            self.db.conn.execute("UPDATE source_scan_status SET last_error=? WHERE chat_id=?",
                                 (type(exc).__name__, chat_id))
            seconds = getattr(exc, "seconds", None)
            if type(exc).__name__ in ("FloodWaitError", "FloodWait", "FloodPremiumWaitError") and isinstance(seconds, (int, float)):
                until = self.clock() + max(1, seconds)
                self.db.conn.execute("""INSERT INTO scanner_control VALUES('flood_until',?)
                    ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)""", (until,))

    def _begin(self, chat_id):
        with self.db.tx():
            row = self.db.conn.execute("SELECT checkpoint FROM sources WHERE chat_id=? AND enabled=1 AND chat_id NOT IN (SELECT chat_id FROM manual_sources)", (chat_id,)).fetchone()
            if row is None:
                raise StateError("Source unknown or disabled")
            self.db.conn.execute("INSERT OR IGNORE INTO source_scan_status(chat_id) VALUES(?)", (chat_id,))
            status = self.db.conn.execute("SELECT * FROM source_scan_status WHERE chat_id=?", (chat_id,)).fetchone()
            return row[0], status["snapshot_id"]

    @staticmethod
    def _file(message):
        # Read document metadata only: no message body, caption or raw_text.
        if getattr(message, "noforwards", False):
            return None
        doc = getattr(message, "document", None)
        if doc is None:
            return None
        name = getattr(getattr(message, "file", None), "name", None)
        if not isinstance(name, str):
            return None
        low = name.lower()
        match = VOLUME.fullmatch(name)
        kind = "volume" if match and int(match.group(1)) > 0 else (
            "edz" if low.endswith(".edz") else "7z" if low.endswith(".7z") else None)
        if kind is None:
            return None
        if "/" in name or "\\" in name or len(name.encode("utf-8")) > 255 or any(ord(c)<32 or ord(c)==127 for c in name):
            raise StateError("Unsafe source filename requires review")
        size = getattr(doc, "size", None)
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0 or size > 2**63-1:
            raise StateError("Invalid document size requires review")
        return (message.id, name, kind, size)

    async def scan(self, chat_id: int) -> ScanResult:
        async with self._lock:
            if self._cooldown() > self.clock():
                raise ScanCooldown("Telegram account cooling down")
            cursor, snapshot = self._begin(chat_id)
            scanned = files = 0
            try:
                if snapshot is None:
                    source_latest = getattr(self.client, "source_latest", None)
                    newest = await source_latest(chat_id) if source_latest is not None else await self.client.get_messages(chat_id, limit=1)
                    snapshot = max(cursor, int(newest[0].id) if newest else 0)
                    with self.db.tx():
                        self.db.conn.execute("UPDATE source_scan_status SET snapshot_id=? WHERE chat_id=?", (snapshot,chat_id))
                if snapshot < cursor:
                    raise StateError("Snapshot behind checkpoint")
                batch = []
                last = cursor
                history = getattr(self.client, "iter_source_messages", self.client.iter_messages)
                async for msg in history(chat_id, min_id=cursor, max_id=snapshot+1, reverse=True):
                    mid = msg.id
                    if not isinstance(mid,int) or not last < mid <= snapshot:
                        raise StateError("Source iterator out of order or outside snapshot")
                    item = self._file(msg)
                    if item is not None:
                        batch.append(item)
                        files += 1
                    last = mid
                    scanned += 1
                    if scanned % self.page_size == 0:
                        self.db.scan_batch(chat_id, batch, last)
                        batch = []
                # Exhaustion of bounded history is required before completing snapshot.
                self.db.scan_batch(chat_id, batch, snapshot)
                with self.db.tx():
                    self.db.conn.execute("""UPDATE source_scan_status SET initial_complete=1,
                        snapshot_id=NULL,last_success=?,last_error=NULL WHERE chat_id=?""", (self.clock(),chat_id))
                return ScanResult(chat_id, scanned, files, True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._record_error(chat_id,exc)
                raise

    async def run(self, *, poll_seconds: float = 60):
        """One account scheduler. Periodic catch-up, also woken by live events."""
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        while True:
            self._wake.clear()
            ids = [r[0] for r in self.db.conn.execute("SELECT chat_id FROM sources WHERE enabled=1 AND chat_id NOT IN (SELECT chat_id FROM manual_sources) ORDER BY chat_id")]
            for chat_id in ids:
                if self._cooldown() > self.clock():
                    break
                try:
                    await self.scan(chat_id)
                except ScanCooldown:
                    break
                except (OSError, ConnectionError, StateError) as exc:
                    LOG.warning("Source %s scan held: %s", chat_id, type(exc).__name__)
                except Exception as exc:
                    # Unknown Telegram errors stay visible and retry on later cycle.
                    LOG.error("Source %s scan failed: %s", chat_id, type(exc).__name__)
            delay = max(poll_seconds, self._cooldown()-self.clock())
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
