"""Explicit read-only Telegram acceptance CLI. No production worker entrypoint."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from telethon import TelegramClient

from .state_v2 import StateV2, StateError
from .supervisor_v2 import InstanceLock
from .source_scanner import SourceScanner
from .telegram_read_v2 import ReadTransport
from .destination_inventory import DestinationInventory
from .caption_inventory_v2 import CaptionInventoryVerifier
import time


# Only reviewed, constant messages may be disclosed. Never print arbitrary
# Telethon exceptions, which may contain credentials or user data.
SAFE_STATE_REASONS = {
    "Expected reader user ID required": "EXPECTED_USER_ID_REQUIRED",
    "Reader login required": "LOGIN_REQUIRED",
    "Reader identity mismatch": "IDENTITY_MISMATCH",
    "Chat not allowed": "CHAT_NOT_ALLOWED",
    "Resolved chat identity mismatch": "CHAT_IDENTITY_MISMATCH",
    "Protected channel is not eligible": "PROTECTED_CHANNEL",
    "Channel membership required": "MEMBERSHIP_REQUIRED",
    "Message chat identity mismatch": "MESSAGE_CHAT_MISMATCH",
    "Protected message": "PROTECTED_MESSAGE",
    "Message ID mismatch": "MESSAGE_ID_MISMATCH",
    "Unsafe session path": "UNSAFE_SESSION_PATH",
    "Telegram cooldown active": "COOLDOWN_ACTIVE",
    "Source permission probe incomplete": "SOURCE_PERMISSION_INCOMPLETE",
}


def diagnostic_reason(exc):
    if isinstance(exc, StateError):
        return SAFE_STATE_REASONS.get(str(exc), "STATE_ERROR")
    if isinstance(exc, BlockingIOError):
        return "LOCK_BUSY"
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    if isinstance(exc, ValueError):
        return "VALUE_ERROR"
    return type(exc).__name__


async def checked_probe(operation, *, slot, stage, chat=None):
    try:
        return await operation
    except Exception as exc:
        result={"reader_slot":slot,"stage":stage,"reason":diagnostic_reason(exc)}
        if chat is not None:
            result["chat_id"]=chat
        print(json.dumps(result),file=sys.stderr,flush=True)
        raise


async def probe_peer(transport, peer, dest, *, slot):
    role="destination" if peer==dest else "source"
    if role=="source":
        eligible=await checked_probe(transport.source_access(peer),slot=slot,stage=role,chat=peer)
        if not eligible:
            print(json.dumps({"reader_slot":slot,"chat_id":peer,"role":role,
                              "channel_access":"ok","channel_protected":True,
                              "policy":"legacy_per_message",
                              "download_eligibility":"not_tested"}),flush=True)
        newest=await checked_probe(transport.source_latest(peer),slot=slot,stage=role,chat=peer)
    else:
        newest=await checked_probe(transport.get_messages(peer,limit=1),slot=slot,stage=role,chat=peer)
    print(json.dumps({"reader_slot":slot,"chat_id":peer,"role":role,
                      "latest_message_id":newest[0].id if newest else 0,"read_access":"ok"}),flush=True)
    return True


async def probe_peers(transport, sources, dest, *, slot):
    """Report source failures independently; preserve individual message checks.

    Keep destination and all unexpected failures strict. No DB or message
    downloads in this probe; partial acceptance must not become a PASS.
    """
    held=[]
    for peer in sources:
        try:
            if not await probe_peer(transport,peer,dest,slot=slot):
                held.append(peer)
        except StateError as exc:
            reason=diagnostic_reason(exc)
            if reason not in ("PROTECTED_CHANNEL","PROTECTED_MESSAGE","MEMBERSHIP_REQUIRED"):
                raise
            held.append(peer)
            print(json.dumps({"reader_slot":slot,"chat_id":peer,"role":"source",
                              "read_access":"held","reason":reason}),flush=True)
    await probe_peer(transport,dest,dest,slot=slot)
    return held


def configuration(slot=1):
    if type(slot) is not int or slot not in (1,2):
        raise ValueError("Reader slot must be 1 or 2")
    data=Path(os.environ.get("DATA_DIR","/data"))
    if not data.is_absolute() or data.is_symlink() or not data.is_dir():
        raise ValueError("Existing absolute data directory required")
    raw=os.environ.get(f"API_ID_{slot}","").strip()
    api_hash=os.environ.get(f"API_HASH_{slot}","").strip()
    if not raw.isascii() or not raw.isdigit() or int(raw)<=0 or not api_hash:
        raise ValueError(f"Set API_ID_{slot} and API_HASH_{slot} on host")
    api_id=int(raw)
    return data,api_id,api_hash


def session_path(data,slot):
    if type(slot) is not int or slot not in (1,2):
        raise ValueError("Reader slot must be 1 or 2")
    # Preserve the existing first reader session; never reuse the legacy session.
    path=data/("reader-v2" if slot==1 else "reader-v2-2")
    if path.with_suffix(".session").is_symlink():
        raise StateError("Unsafe session path")
    return path


def chats():
    sources=tuple(int(x.strip()) for x in os.environ.get("SOURCE_CHATS","").split(",") if x.strip())
    dest=int(os.environ.get("DEST_CHAT","0"))
    if not sources or len(set(sources))!=len(sources) or any(x>=0 for x in sources) or dest>=0 or dest in sources:
        raise ValueError("Distinct numeric SOURCE_CHATS and DEST_CHAT required")
    return sources,dest


def record_flood(db,exc):
    seconds=getattr(exc,"seconds",None)
    if type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError","SlowModeWaitError","SlowModeWait") and isinstance(seconds,(int,float)):
        with db.tx():
            db.conn.execute("""INSERT INTO scanner_control VALUES('flood_until',?)
                ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)""",(time.time()+max(1,seconds),))


async def run(command,data,api_id,api_hash,message_id=None,*,slot=1):
    session=session_path(data,slot)
    client=TelegramClient(str(session),api_id,api_hash,
                          request_retries=0,connection_retries=1,flood_sleep_threshold=0)
    try:
        if command=="login":
            if not sys.stdin.isatty():
                raise StateError("Interactive terminal required for login")
            await client.start()
            me=await client.get_me()
            if me is None or getattr(me,"bot",False):
                raise StateError("Reader must be a user account")
            print(json.dumps({"reader_slot":slot,"reader_user_id":me.id,"login":"ok"}))
            return
        sources,dest=chats()
        if command in ("inventory","retry-inventory") and os.environ.get("EDZ_DESTINATION_FROZEN")!="true":
            raise StateError("Inventory requires explicit destination writer freeze")
        if command!="probe" and (data/"state-v2.sqlite3").exists():
            cooldown_db=StateV2(data/"state-v2.sqlite3")
            try:
                row=cooldown_db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
                if row and row[0]>time.time():
                    raise StateError("Telegram cooldown active")
            finally:
                cooldown_db.close()
        await asyncio.wait_for(client.connect(),90)
        transport=ReadTransport(client,(*sources,dest),source_chats=sources)
        account=await checked_probe(transport.check_account(int(os.environ.get("READER_USER_ID","0"))),slot=slot,stage="account")
        # Populate the session's peer cache from already accessible dialogs;
        # no dialog messages, captions or titles are printed or stored by us.
        await checked_probe(asyncio.wait_for(client.get_dialogs(),180),slot=slot,stage="dialogs")
        if command=="probe":
            held=await probe_peers(transport,sources,dest,slot=slot)
            print(json.dumps({"reader_slot":slot,"reader_user_id":account,"mode":"read-only",
                              "result":"partial" if held else "ok","held_sources":held}),flush=True)
            if held:
                raise StateError("Source permission probe incomplete")
            return
        peers=(dest,) if command in ('inventory','retry-inventory') else (*sources,dest)
        for peer in peers:
            if not await probe_peer(transport,peer,dest,slot=slot):
                raise StateError("Source permission probe incomplete")
        db=StateV2(data/"state-v2.sqlite3")
        try:
            with db.tx():
                if (db.conn.execute("SELECT 1 FROM publish").fetchone()
                    or db.conn.execute("SELECT 1 FROM update_requests").fetchone()
                    or db.conn.execute("SELECT 1 FROM jobs WHERE state='active'").fetchone()):
                    raise StateError("Catalog CLI cannot operate on an active or previously publishing runtime")
                db.conn.execute("UPDATE runtime_control SET paused=1 WHERE id=1")
                db.conn.execute("UPDATE publish_policy SET enabled=0 WHERE id=1")
            db.bind_destination(dest)
            if command in ("inventory","retry-inventory"):
                verifier=CaptionInventoryVerifier(dest)
                inventory=DestinationInventory(db,transport,verifier,caption_only=True,on_progress=lambda cursor,snapshot:
                    print(json.dumps({"inventory_cursor":cursor,"snapshot":snapshot,"mode":"caption-only"}),flush=True))
                if command=="retry-inventory":
                    try:
                        result=await inventory.retry_unresolved(dest,message_id)
                    except Exception as exc:
                        record_flood(db,exc)
                        raise
                    print(json.dumps({"message_id":message_id,"caption_indexed":result}))
                    return
                current=db.conn.execute("SELECT complete,highwater FROM destination WHERE chat_id=?",(dest,)).fetchone()
                if current["complete"]:
                    latest=await transport.get_messages(dest,limit=1)
                    high=latest[0].id if latest else 0
                    if high!=current["highwater"]:
                        with db.tx():
                            db.conn.execute("UPDATE destination SET complete=0 WHERE chat_id=?",(dest,))
                        raise StateError("Destination changed after completed inventory; operator review required")
                    print(json.dumps({"inventory_complete":True,"highwater":high,"publish_enabled":False}))
                    return
                try:
                    result=await inventory.scan(dest)
                except Exception as exc:
                    record_flood(db,exc)
                    raise
                print(json.dumps({"cursor":result.cursor,"unresolved":result.unresolved,
                                  "inventory_complete":result.complete,"mode":"caption-only","downloaded_bytes":0,"publish_enabled":False}),flush=True)
                return
            scanner=SourceScanner(db,transport)
            for peer in sources:
                db.add_source(peer)
                result=await scanner.scan(peer)
                print(json.dumps({"chat_id":peer,"scanned":result.scanned,"files":result.files,
                                  "initial_complete":result.complete}),flush=True)
            count=db.conn.execute("SELECT count(*) FROM source_files").fetchone()[0]
            print(json.dumps({"catalog_files":count,"mode":"metadata-only","publish_enabled":False}))
        finally:
            db.close()
    finally:
        await client.disconnect()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("login","probe","catalog","inventory","retry-inventory"))
    parser.add_argument("--message-id",type=int)
    parser.add_argument("--reader",type=int,choices=(1,2),default=1)

    args=parser.parse_args()
    if (args.command=="retry-inventory") != (args.message_id is not None) or (args.message_id is not None and args.message_id<=0):
        parser.error("--message-id is required only for retry-inventory")
    os.umask(0o077)
    try:
        data,api_id,api_hash=configuration(args.reader)
        # Same lock inode as legacy run, plus the v2 supervisor lock.
        with InstanceLock(data/"edzbot.lock"), InstanceLock(data/"runtime.lock"):
            asyncio.run(run(args.command,data,api_id,api_hash,args.message_id,slot=args.reader))
    except (Exception,KeyboardInterrupt) as exc:
        # Do not leak credentials, phone numbers or Telegram exception payloads.
        print("READ_ONLY_STOPPED: "+diagnostic_reason(exc),file=sys.stderr)
        raise SystemExit(1)


if __name__=="__main__":
    main()
