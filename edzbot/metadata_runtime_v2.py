"""24/7 metadata worker; never sends or downloads Telegram documents.

Caption observations are provisional. The destination publish gate stays
closed because this continuous scan cannot assert an exclusive writer freeze.
"""
import asyncio
import json
import os
import time

from telethon import TelegramClient

from .read_cli_v2 import configuration, session_path, chats, record_flood, diagnostic_reason
from .state_v2 import StateV2, StateError
from .supervisor_v2 import InstanceLock
from .source_scanner import SourceScanner
from .telegram_read_v2 import ReadTransport
from .destination_inventory import DestinationInventory
from .caption_inventory_v2 import CaptionInventoryVerifier


def log(**fields):
    print(json.dumps({"ts":time.time(),**fields}),flush=True)


async def serve(db,data,api_id,api_hash,slot):
    sources,dest=chats()
    expected=int(os.environ["READER_USER_ID"])
    client=TelegramClient(str(session_path(data,slot)),api_id,api_hash,
        request_retries=0,connection_retries=1,flood_sleep_threshold=0)
    try:
        await asyncio.wait_for(client.connect(),90)
        transport=ReadTransport(client,(*sources,dest),source_chats=sources)
        await transport.check_account(expected)
        await asyncio.wait_for(client.get_dialogs(),180)
        db.bind_destination(dest)
        for peer in sources:
            db.add_source(peer)
        scanner=SourceScanner(db,transport)
        inv=DestinationInventory(db,transport,CaptionInventoryVerifier(dest),caption_only=True,
            on_progress=lambda cursor,snapshot:log(worker="caption_index",cursor=cursor,snapshot=snapshot))
        while True:
            row=db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
            if row and row[0]>time.time():
                delay=max(1,row[0]-time.time())
                log(state="cooldown",seconds=round(delay))
                await asyncio.sleep(delay)
                continue
            for peer in sources:
                try:
                    r=await scanner.scan(peer)
                    log(worker="source",chat_id=peer,scanned=r.scanned,files=r.files,complete=r.complete)
                except Exception as exc:
                    record_flood(db,exc)
                    log(worker="source",chat_id=peer,error=diagnostic_reason(exc))
                    if getattr(exc,"seconds",None) is not None:
                        break
            cooldown=db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
            if cooldown and cooldown[0]>time.time():
                continue
            try:
                # Keep the publish gate closed before and after each inventory
                # cycle. A crash cannot enable publication: publish_policy=0.
                with db.tx():
                    db.conn.execute("UPDATE publish_policy SET enabled=0")
                    db.conn.execute("UPDATE destination SET complete=0 WHERE chat_id=?",(dest,))
                result=await inv.scan(dest)
                with db.tx():
                    db.conn.execute("UPDATE destination SET complete=0 WHERE chat_id=?",(dest,))
                log(worker="caption_index",cursor=result.cursor,unresolved=result.unresolved,
                    snapshot_complete=result.complete,downloaded_bytes=0,
                    parts=db.conn.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=?",(dest,)).fetchone()[0])
            except Exception as exc:
                record_flood(db,exc)
                log(worker="caption_index",error=diagnostic_reason(exc))
            log(state="running",mode="metadata-only",publish_enabled=False,
                catalog=db.conn.execute("SELECT count(*) FROM source_files").fetchone()[0])
            await asyncio.sleep(300)
    finally:
        await client.disconnect()


def main():
    os.umask(0o077)
    data,api_id,api_hash=configuration(1)
    with InstanceLock(data/"edzbot.lock"), InstanceLock(data/"runtime.lock"):
        db=StateV2(data/"state-v2.sqlite3")
        try:
            if db.conn.execute("PRAGMA quick_check").fetchone()[0]!="ok" or db.conn.execute("PRAGMA foreign_key_check").fetchone():
                raise StateError("Database integrity failure")
            with db.tx():
                if db.conn.execute("SELECT 1 FROM publish").fetchone() or db.conn.execute("SELECT 1 FROM update_requests").fetchone() or db.conn.execute("SELECT 1 FROM jobs WHERE state='active'").fetchone():
                    raise StateError("Existing production claims require reconciliation")
                db.conn.execute("UPDATE runtime_control SET paused=1")
                db.conn.execute("UPDATE publish_policy SET enabled=0")
            asyncio.run(serve(db,data,api_id,api_hash,1))
        finally:
            db.close()

if __name__=="__main__":
    main()
