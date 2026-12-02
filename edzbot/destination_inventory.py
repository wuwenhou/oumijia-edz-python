"""Phase 3: read-only, resumable destination inventory.

The verifier returns Part keys. Caption-only evidence is marked separately.
Run under an exclusive instance lock with destination writers disabled.
"""
from __future__ import annotations
import asyncio
from dataclasses import dataclass
from pathlib import Path
from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException
from xml.etree.ElementTree import ParseError

from .archive import list_members, read_member
from .state_v2 import StateError, StateV2
from .source_scanner import SourceScanner
from .filename_inventory_v2 import is_file_key


def verified_manifest_keys(path: Path, sevenzip: str = "7z", *, allow_duplicate_packages=False) -> tuple[str, ...]:
    """Extract exact manifest keys, rejecting malformed or ambiguous manifests."""
    listing = list_members(path, sevenzip, max_files=100000, max_bytes=150*1024**3)
    entries = [m for m in listing.members if m.path.casefold() == "manifest.xml"]
    if len(entries) != 1:
        raise ValueError("Missing or ambiguous manifest")
    try:
        root = ET.fromstring(read_member(path, sevenzip, entries[0], max_bytes=32*1024**2))
    except (ParseError, DefusedXmlException) as exc:
        raise ValueError("Invalid or unsafe manifest XML") from exc
    local = lambda tag: tag.rsplit("}", 1)[-1].lower()
    if local(root.tag) != "manifest":
        raise ValueError("Invalid manifest root")
    keys = tuple(n.attrib.get("key", "") for n in root.iter()
                 if local(n.tag) == "package" and n.attrib.get("type","").lower() == "part")
    if any(is_file_key(k) for k in keys):
        raise ValueError("Reserved filename identity in manifest")
    return validate_keys(keys,allow_duplicate_packages=allow_duplicate_packages)


def validate_keys(keys, *, allow_duplicate_packages=False):
    if not isinstance(keys, (tuple,list)) or not keys:
        raise ValueError("No verified Part keys")
    for key in keys:
        if not isinstance(key,str) or not key or key != key.strip() or any(ord(c)<32 or ord(c)==127 for c in key):
            raise ValueError("Malformed Part key")
    if not allow_duplicate_packages and len(set(keys)) != len(keys):
        raise ValueError("Duplicate Part packages in manifest")
    return tuple(keys)


@dataclass(frozen=True)
class InventoryResult:
    cursor: int
    unresolved: int
    complete: bool


class DestinationInventory:
    def __init__(self, db: StateV2, client, verifier, *, on_progress=None, caption_only=False):
        self.db, self.client, self.verifier = db, client, verifier
        self.caption_only=caption_only
        self.lock = asyncio.Lock()
        self.on_progress = on_progress

    def _progress(self, chat):
        with self.db.tx():
            row = self.db.conn.execute("SELECT complete FROM destination WHERE chat_id=?", (chat,)).fetchone()
            if row is None:
                raise StateError("Destination not bound")
            if row[0]:
                raise StateError("Inventory already completed; refresh requires writer interlock")
            if self.db.conn.execute("SELECT 1 FROM publish WHERE state IN ('claimed','ambiguous')").fetchone():
                raise StateError("Outstanding publish claims must be reconciled first")
            if self.db.conn.execute("SELECT 1 FROM update_requests WHERE state IN ('preparing','sending','ambiguous')").fetchone():
                raise StateError("Outstanding update claims must be reconciled first")
            self.db.conn.execute("INSERT OR IGNORE INTO inventory_progress(chat_id) VALUES(?)",(chat,))
            return dict(self.db.conn.execute("SELECT * FROM inventory_progress WHERE chat_id=?",(chat,)).fetchone())

    @staticmethod
    def _candidate(message):
        doc = getattr(message, "document", None)
        if doc is None:
            return False
        name = getattr(getattr(message, "file", None), "name", None)
        # Fail closed on unnamed documents and archives that may contain Parts.
        if not isinstance(name,str) or not name:
            return True
        lower = name.lower()
        return lower.endswith((".edz",".7z",".zip",".rar")) or ".7z." in lower

    async def _keys(self, message):
        item = SourceScanner._file(message)
        if item is None or item[2] != "edz":
            if self.caption_only:
                from .caption_inventory_v2 import CaptionProblem
                raise CaptionProblem("DEST_UNSUPPORTED_DOCUMENT")
            raise ValueError("Unsupported or unnamed destination document")
        return validate_keys(await self.verifier(message))

    async def _verify(self, message):
        if not self._candidate(message):
            return None, None
        try:
            return await self._keys(message), None
        except (ValueError, StateError) as exc:
            # CaptionProblem codes are static and contain no Telegram content.
            from .caption_inventory_v2 import CaptionProblem
            return None, str(exc) if isinstance(exc,CaptionProblem) else type(exc).__name__
        # Network, FloodWait and filesystem failures propagate without moving cursor.

    def _commit(self, chat, mid, keys, error, *, advance):
        with self.db.tx():
            d = self.db.conn.execute("SELECT complete FROM destination WHERE chat_id=?",(chat,)).fetchone()
            p = self.db.conn.execute("SELECT * FROM inventory_progress WHERE chat_id=?",(chat,)).fetchone()
            if d is None or d[0] or p is None or p["snapshot"] is None or not 0 < mid <= p["snapshot"]:
                raise StateError("Inventory state changed")
            if advance and mid <= p["cursor"]:
                raise StateError("Inventory cursor conflict")
            if not advance and not self.db.conn.execute("SELECT 1 FROM inventory_unresolved WHERE destination_id=? AND message_id=?",(chat,mid)).fetchone():
                raise StateError("Message not unresolved")
            old = {r[0] for r in self.db.conn.execute("SELECT part_key FROM receipts WHERE destination_id=? AND message_id=?",(chat,mid))}
            # Filename observations are independent of historical Part receipts.
            old={k for k in old if is_file_key(k)==bool(keys and all(is_file_key(v) for v in keys))}
            if old and (keys is None or old != set(keys)):
                error = "Previously verified manifest changed"
            if error:
                self.db.conn.execute("INSERT OR REPLACE INTO inventory_unresolved VALUES(?,?,?)",(chat,mid,error))
            elif keys is not None:
                for key in keys:
                    self.db._part(key)
                    inserted=self.db.conn.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,'inventory')",(chat,mid,key))
                    if self.caption_only and inserted.rowcount:
                        self.db.conn.execute("INSERT INTO inventory_caption_evidence VALUES(?,?,?)",(chat,mid,key))
                    elif not self.caption_only:
                        self.db.conn.execute("DELETE FROM inventory_caption_evidence WHERE destination_id=? AND message_id=? AND part_key=?",(chat,mid,key))
                self.db.conn.execute("DELETE FROM inventory_unresolved WHERE destination_id=? AND message_id=?",(chat,mid))
            elif not advance:
                raise StateError("Unresolved document cannot become a non-document")
            if advance:
                self.db.conn.execute("UPDATE inventory_progress SET cursor=? WHERE chat_id=?",(mid,chat))

    async def scan(self, chat: int) -> InventoryResult:
        async with self.lock:
            progress = self._progress(chat)
            snapshot, cursor = progress["snapshot"], progress["cursor"]
            if snapshot is None:
                latest = await self.client.get_messages(chat,limit=1)
                snapshot = int(latest[0].id) if latest else 0
                if snapshot < cursor:
                    raise StateError("Destination history regressed")
                with self.db.tx():
                    self.db.conn.execute("UPDATE inventory_progress SET snapshot=? WHERE chat_id=?",(snapshot,chat))
            if not progress["exhausted"]:
                scanned=0
                async for msg in self.client.iter_messages(chat,min_id=cursor,max_id=snapshot+1,reverse=True):
                    mid = msg.id
                    if not isinstance(mid,int) or not cursor < mid <= snapshot:
                        raise StateError("Invalid destination history order")
                    keys,error = await self._verify(msg)
                    self._commit(chat,mid,keys,error,advance=True)
                    cursor = mid
                    scanned+=1
                    if self.on_progress is not None and scanned%100==0:
                        self.on_progress(cursor,snapshot)
                with self.db.tx():
                    self.db.conn.execute("UPDATE inventory_progress SET cursor=?,exhausted=1 WHERE chat_id=?",(snapshot,chat))
            # Detect new posts during scan; keep gate closed until caught up.
            latest = await self.client.get_messages(chat,limit=1)
            highwater = int(latest[0].id) if latest else 0
            with self.db.tx():
                unresolved = self.db.conn.execute("SELECT count(*) FROM inventory_unresolved WHERE destination_id=?",(chat,)).fetchone()[0]
                if highwater > snapshot:
                    self.db.conn.execute("UPDATE inventory_progress SET snapshot=?,exhausted=0 WHERE chat_id=?",(highwater,chat))
                    return InventoryResult(snapshot,unresolved,False)
                if highwater < snapshot:
                    raise StateError("Destination history regressed; review deletions")
                if unresolved:
                    return InventoryResult(snapshot,unresolved,False)
                # Only this completed bounded scan may open the inventory gate.
                self.db.conn.execute("UPDATE destination SET complete=1,highwater=? WHERE chat_id=? AND complete=0",(snapshot,chat))
                return InventoryResult(snapshot,0,True)

    async def retry_unresolved(self, chat: int, message_id: int):
        async with self.lock:
            self._progress(chat)
            if not self.db.conn.execute("SELECT 1 FROM inventory_unresolved WHERE destination_id=? AND message_id=?",(chat,message_id)).fetchone():
                raise StateError("Message not unresolved")
            msg = await self.client.get_messages(chat, ids=message_id)
            if msg is None or msg.id != message_id:
                raise StateError("Unresolved remote document unavailable")
            keys,error = await self._verify(msg)
            self._commit(chat,message_id,keys,error,advance=False)
            return not bool(self.db.conn.execute("SELECT 1 FROM inventory_unresolved WHERE destination_id=? AND message_id=?",(chat,message_id)).fetchone())
