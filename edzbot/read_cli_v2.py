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


def configuration():
    data=Path(os.environ.get("DATA_DIR","/data"))
    if not data.is_absolute() or data.is_symlink() or not data.is_dir():
        raise ValueError("Existing absolute data directory required")
    api_id=int(os.environ.get("API_ID","0"))
    api_hash=os.environ.get("API_HASH","").strip()
    if api_id<=0 or not api_hash:
        raise ValueError("Set API_ID and API_HASH on host")
    return data,api_id,api_hash


def chats():
    sources=tuple(int(x.strip()) for x in os.environ.get("SOURCE_CHATS","").split(",") if x.strip())
    dest=int(os.environ.get("DEST_CHAT","0"))
    if not sources or len(set(sources))!=len(sources) or any(x>=0 for x in sources) or dest>=0 or dest in sources:
        raise ValueError("Distinct numeric SOURCE_CHATS and DEST_CHAT required")
    return sources,dest


async def run(command,data,api_id,api_hash):
    # A separate session, not the old v16.3.2 session.
    session=data/"reader-v2"
    if session.with_suffix(".session").is_symlink():
        raise StateError("Unsafe session path")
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
            print(json.dumps({"reader_user_id":me.id,"login":"ok"}))
            return
        sources,dest=chats()
        await asyncio.wait_for(client.connect(),90)
        transport=ReadTransport(client,(*sources,dest))
        account=await transport.check_account(int(os.environ.get("READER_USER_ID","0")))
        # Populate the session's peer cache from already accessible dialogs;
        # no dialog messages, captions or titles are printed or stored by us.
        await asyncio.wait_for(client.get_dialogs(),180)
        for peer in (*sources,dest):
            newest=await transport.get_messages(peer,limit=1)
            print(json.dumps({"chat_id":peer,"role":"destination" if peer==dest else "source",
                              "latest_message_id":newest[0].id if newest else 0,"read_access":"ok"}),flush=True)
        if command=="probe":
            print(json.dumps({"reader_user_id":account,"mode":"read-only","result":"ok"}))
            return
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
    parser.add_argument("command",choices=("login","probe","catalog"))
    args=parser.parse_args()
    os.umask(0o077)
    try:
        data,api_id,api_hash=configuration()
        # Same lock inode as legacy run, plus the v2 supervisor lock.
        with InstanceLock(data/"edzbot.lock"), InstanceLock(data/"runtime.lock"):
            asyncio.run(run(args.command,data,api_id,api_hash))
    except (Exception,KeyboardInterrupt) as exc:
        # Do not leak credentials, phone numbers or Telegram exception payloads.
        print("READ_ONLY_STOPPED: "+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)


if __name__=="__main__":
    main()
