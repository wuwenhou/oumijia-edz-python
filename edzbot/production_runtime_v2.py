"""Exclusive continuous V2 runtime. One shared SQLite, two readers, four bots."""
from __future__ import annotations
import asyncio
import datetime
import json
import logging
import os
import sqlite3
import traceback
import time
from pathlib import Path

from telethon import TelegramClient, events, utils
from .read_cli_v2 import configuration, session_path, chats, record_flood, diagnostic_reason
from .bot_preflight_v2 import configuration as bot_config, probe_bots
from .state_v2 import StateV2, StateError
from .supervisor_v2 import InstanceLock, Supervisor
from .source_scanner import SourceScanner
from .telegram_read_v2 import ReadTransport
from .destination_inventory import DestinationInventory, InventoryResult
from .caption_inventory_v2 import CaptionInventoryVerifier
from .download_manager import DownloadManager
from .processor_v2 import Processor
from .publisher_v2 import Publisher, set_publish_enabled, _inventory_ready
from .update_publisher import UpdatePublisher
from .cleanup_v2 import Cleanup
from .control_v2 import Control
from .held_export import HeldExporter
from .telegram_publish_transport_v2 import TelegramPublisherTransport, SendPacer
from .bot_api_runtime_v2 import BotAPIPublisher, BotAPI
from .volume_runtime_v2 import plan_observed
from .limits_v2 import GIB
from .filename_inventory_v2 import index_filenames, name_ready

def log(**fields):
    print(json.dumps({"ts":time.time(),**fields},ensure_ascii=False),flush=True)

def cooldown(db):
    r=db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
    return max(0,r[0]-time.time()) if r else 0

def stat(db,dest):
    return {"queue":{f"{r[0]}:{r[1]}":r[2] for r in db.conn.execute("SELECT stage,state,count(*) FROM jobs GROUP BY stage,state")},
        "parts":db.conn.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=? AND part_key NOT LIKE '@edz-file:%'",(dest,)).fetchone()[0],
        "filenames":db.conn.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=? AND part_key LIKE '@edz-file:%'",(dest,)).fetchone()[0],
        "filename_ready":name_ready(db,dest),
        "posted":db.conn.execute("SELECT count(*) FROM publish WHERE state='posted'").fetchone()[0],
        "ambiguous":db.conn.execute("SELECT count(*) FROM publish WHERE state='ambiguous'").fetchone()[0],
        "unresolved":db.conn.execute("SELECT count(*) FROM inventory_unresolved WHERE destination_id=?",(dest,)).fetchone()[0],
        "paused":bool(db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]),
        "upload":bool(db.conn.execute("SELECT enabled FROM publish_policy").fetchone()[0]),
        "free_gib":round(__import__("shutil").disk_usage("/data").free/GIB,2)}

def local_backup(data):
    root=data/"backups"
    root.mkdir(mode=0o700,exist_ok=True)
    if root.is_symlink():
        raise StateError("Unsafe backup directory")
    now=datetime.datetime.now(datetime.timezone.utc)
    name=now.strftime("%G-W%V")+".sqlite3"
    path=root/name
    if path.exists():
        return
    tmp=root/(name+".tmp-"+str(os.getpid()))
    try:
        with sqlite3.connect(data/"state-v2.sqlite3") as src,sqlite3.connect(tmp) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0]!="ok" or dst.execute("PRAGMA foreign_key_check").fetchone():
                raise StateError("Backup validation failed")
        with tmp.open("rb") as f: os.fsync(f.fileno())
        os.replace(tmp,path)
        fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
        log(worker="backup",state="done",file=name)
    finally:
        if tmp.exists(): tmp.unlink()

async def run(db,data,owner):
    log(stage="configuration")
    sources,dest=chats()
    tokens,bot_dest,control_chat,admins=bot_config(os.environ)
    if bot_dest!=dest: raise StateError("Destination mismatch")
    incoming,work,held=(data/n for n in ("incoming","work","held"))
    for p in (incoming,work,held):
        p.mkdir(mode=0o700,exist_ok=True)
        if p.is_symlink(): raise StateError("Unsafe storage root")
    db.bind_destination(dest)
    for src in sources: db.add_source(src)
    clients=[]
    readers=[]
    bots=[]
    tasks=[]
    try:
        log(stage="bot_preflight")
        preflight=await asyncio.to_thread(probe_bots,tokens,dest,control_chat,admins)
        log(stage="bot_preflight",state="ok")
        ids=[r["bot_id"] for r in preflight if r["role"].startswith("publisher")]
        for slot in (1,2):
            log(stage="reader_connect",slot=slot)
            _,api_id,api_hash=configuration(slot)
            client=TelegramClient(str(session_path(data,slot)),api_id,api_hash,
                request_retries=0,connection_retries=1,flood_sleep_threshold=0)
            clients.append(client)
            await asyncio.wait_for(client.connect(),90)
            allowed=tuple(r[0] for r in db.conn.execute("SELECT chat_id FROM sources"))
            reader=ReadTransport(client,(*allowed,dest),source_chats=allowed)
            await reader.check_account(int(os.environ[f"READER_USER_ID_{slot}"]))
            await asyncio.wait_for(client.get_dialogs(),180)
            readers.append(reader)
            log(stage="reader_connect",slot=slot,state="ok")
        if int(os.environ["READER_USER_ID_1"])==int(os.environ["READER_USER_ID_2"]):
            raise StateError("Reader identities must differ")
        _,api_id,api_hash=configuration(1)
        pacer=SendPacer(db,6)
        adapters=[]
        for slot,token in enumerate(tokens,1):
            log(stage="publisher_connect",slot=slot)
            path=data/f"publisher-v2-{slot}"
            if path.with_suffix(".session").is_symlink(): raise StateError("Unsafe bot session")
            bot=TelegramClient(str(path),api_id,api_hash,request_retries=0,connection_retries=1,flood_sleep_threshold=0)
            clients.append(bot)
            try:
                await asyncio.wait_for(bot.start(bot_token=token),120)
                me=await bot.get_me()
                if me is None or not me.bot or me.id!=ids[slot-1]:
                    raise StateError("Publisher identity mismatch")
                log(stage="publisher_peer",slot=slot)
                try:
                    peer=await asyncio.wait_for(bot.get_input_entity(dest),90)
                except ValueError:
                    entity=await readers[0].entity(dest)
                    username=getattr(entity,"username",None)
                    if not username:
                        raise
                    peer=await asyncio.wait_for(bot.get_input_entity(username),90)
                if utils.get_peer_id(peer)!=dest: raise StateError("Publisher destination mismatch")
                adapters.append((TelegramPublisherTransport(bot,peer,readers[1],dest,pacer),2*GIB))
                log(worker=f"publisher{slot}",state="connected",transport="mtproto")
            except ValueError as exc:
                # A fresh MTProto session may lack the private channel entity.
                # Bot API was independently authenticated and its posting rights
                # verified above. Do not copy user access hashes into bot sessions.
                await bot.disconnect()
                clients.remove(bot)
                adapters.append((BotAPIPublisher(BotAPI(token),readers[1],dest,pacer),50*1024**2))
                log(worker=f"publisher{slot}",state="connected",transport="bot_api",max_mib=50,
                    fallback=type(exc).__name__)
        log(stage="bind_workers")
        structural=os.getenv("EDZ_AUTO_STRUCTURAL","false").lower()=="true"
        caption_duplicates=os.getenv("EDZ_CAPTION_DUPLICATE_CLEANUP","false").lower()=="true"
        publishers=[Publisher(db,adapter,
            slot=i,account_id=ids[i-1],destination_id=dest,roots=(incoming,work),
            max_upload_bytes=min(cap,int(float(os.getenv("MAX_UPLOAD_GB","2"))*GIB)),
            structural_auto=structural,preserve_archive=True) for i,(adapter,cap) in enumerate(adapters,1)]
        updates=[UpdatePublisher(p) for p in publishers]
        supervisor=Supervisor(db,owner)
        cleanup=Cleanup(db,incoming,work,dest,enabled=True,caption_duplicates=caption_duplicates)
        with db.tx():
            db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES('operator_paused',0)")
            db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES('operator_upload',1)")
        def wanted(key):
            return bool(db.conn.execute("SELECT value FROM scanner_control WHERE key=?",(key,)).fetchone()[0])
        supervisor.startup(cleanup)
        with db.tx():
            db.conn.execute("UPDATE publish_policy SET enabled=0")
            # One-time retry after restoring the legacy structural verification.
            # Reuse durable downloads and committed outputs, never replay sends.
            if not db.conn.execute("SELECT 1 FROM scanner_control WHERE key='processor_legacy_verify_retry_v1'").fetchone():
                db.conn.execute("""UPDATE process_members SET state='queued',reason=NULL
                    WHERE state='held' AND job_id IN (
                      SELECT p.id FROM jobs p JOIN jobs d ON d.chat_id=p.chat_id AND d.message_id=p.message_id
                      WHERE p.stage='process' AND p.state='held' AND d.stage='download' AND d.state='done'
                    )""")
                n=db.conn.execute("""UPDATE jobs SET state='queued',token=NULL
                    WHERE stage='process' AND state='held' AND EXISTS(
                      SELECT 1 FROM jobs d WHERE d.chat_id=jobs.chat_id AND d.message_id=jobs.message_id
                      AND d.stage='download' AND d.state='done')""").rowcount
                db.conn.execute("INSERT INTO scanner_control VALUES('processor_legacy_verify_retry_v1',1)")
                log(worker="processor",state="retry_existing_downloads",count=n)
            # Retry only members rejected by the previous duplicate-package gate.
            if not db.conn.execute("SELECT 1 FROM scanner_control WHERE key='processor_duplicate_package_retry_v1'").fetchone():
                ids=[r[0] for r in db.conn.execute("""SELECT DISTINCT m.job_id FROM process_members m
                    JOIN jobs p ON p.id=m.job_id JOIN jobs d ON d.chat_id=p.chat_id AND d.message_id=p.message_id
                    WHERE m.state='held' AND m.reason='ValueError: Duplicate Part packages in manifest'
                    AND p.stage='process' AND p.state='held' AND d.stage='download' AND d.state='done'""")]
                for job_id in ids:
                    db.conn.execute("UPDATE process_members SET state='queued',reason=NULL WHERE job_id=? AND state='held' AND reason='ValueError: Duplicate Part packages in manifest'",(job_id,))
                    db.conn.execute("UPDATE jobs SET state='queued',token=NULL WHERE id=? AND state='held'",(job_id,))
                db.conn.execute("INSERT INTO scanner_control VALUES('processor_duplicate_package_retry_v1',1)")
                log(worker="processor",state="retry_duplicate_packages",count=len(ids))
            # Preserve old rows/files; replan only unposted archive members.
            db.conn.execute("UPDATE filename_inventory SET complete=0 WHERE destination_id=?",(dest,))
            if not db.conn.execute("SELECT 1 FROM scanner_control WHERE key='archive_original_migration_v1'").fetchone():
                candidates=db.conn.execute("""SELECT m.job_id,m.ordinal FROM process_members m JOIN jobs j ON j.id=m.job_id
                    JOIN source_files f USING(chat_id,message_id)
                    WHERE f.kind IN ('7z','volume') AND NOT EXISTS(
                        SELECT 1 FROM member_parts mp JOIN publish p ON p.output_id=mp.output_id
                        WHERE mp.job_id=m.job_id AND mp.ordinal=m.ordinal)
                    AND NOT EXISTS(SELECT 1 FROM member_parts mp JOIN outputs o ON o.id=mp.output_id
                        JOIN cleanup_journal c ON c.path=o.path WHERE mp.job_id=m.job_id AND mp.ordinal=m.ordinal)
                    AND NOT EXISTS(SELECT 1 FROM jobs d JOIN cleanup_journal c ON c.path=d.path
                        WHERE d.chat_id=j.chat_id AND d.message_id=j.message_id AND d.stage='download')""").fetchall()
                for member in candidates:
                    db.conn.execute("INSERT OR IGNORE INTO archive_superseded_members SELECT * FROM member_parts WHERE job_id=? AND ordinal=?",tuple(member))
                    db.conn.execute("DELETE FROM member_parts WHERE job_id=? AND ordinal=?",tuple(member))
                    db.conn.execute("UPDATE process_members SET state='queued',reason=NULL WHERE job_id=? AND ordinal=?",tuple(member))
                    db.conn.execute("UPDATE jobs SET state='queued',token=NULL WHERE id=? AND state IN ('done','held')",(member[0],))
                db.conn.execute("INSERT INTO scanner_control VALUES('archive_original_migration_v1',1)")
                log(worker="processor",state="archive_original_migration",members=len(candidates))
        # Positive reconciliation before catch-up indexing. Never resend uncertain claims.
        async def reconcile():
            for p,u in zip(publishers,updates):
                for row in db.conn.execute("SELECT token FROM publish_attempts WHERE slot=? AND stage='ambiguous'",(p.slot,)).fetchall():
                    await p.reconcile(row[0])
                for row in db.conn.execute("SELECT token FROM update_requests WHERE slot=? AND state='ambiguous'",(p.slot,)).fetchall():
                    await u.reconcile(row[0])
        await reconcile()
        inventory=DestinationInventory(db,readers[0],CaptionInventoryVerifier(dest),caption_only=True,
            on_progress=lambda cursor,snapshot:log(worker="inventory",cursor=cursor,snapshot=snapshot))
        async def catchup():
            # Never scan concurrently with our sends; called before starting workers.
            with db.tx(): db.conn.execute("UPDATE destination SET complete=0 WHERE chat_id=?",(dest,))
            result=await inventory.scan(dest)
            log(worker="inventory",cursor=result.cursor,complete=result.complete,unresolved=result.unresolved)
            return result
        def unsettled():
            return bool(db.conn.execute("SELECT 1 FROM publish WHERE state IN ('claimed','ambiguous')").fetchone()
                or db.conn.execute("SELECT 1 FROM update_requests WHERE state IN ('preparing','sending','ambiguous')").fetchone())
        def inventory_state():
            p=db.conn.execute("SELECT cursor FROM inventory_progress WHERE chat_id=?",(dest,)).fetchone()
            return InventoryResult(p[0] if p else 0,stat(db,dest)["unresolved"],_inventory_ready(db,dest))
        result=inventory_state()
        if not unsettled():
            try:
                result=await catchup()
                while not result.complete and result.unresolved==0 and not cooldown(db):
                    result=await catchup()
            except Exception as exc:
                record_flood(db,exc)
                log(worker="inventory",error=diagnostic_reason(exc))
                result=inventory_state()
        else:
            log(worker="inventory",state="deferred_pending_reconciliation")
        scanner=SourceScanner(db,readers[0])
        def enable_source(chat):
            for r in readers:
                r.chats=frozenset((*r.chats,chat))
                r.source_chats=frozenset((*r.source_chats,chat))
        async def check_source(chat):
            # Validate both reader memberships before admitting a new source.
            for r in readers:
                ent=await r.client.get_entity(chat)
                if utils.get_peer_id(ent)!=chat or getattr(ent,"left",False) or getattr(ent,"kicked",False) or getattr(ent,"noforwards",False):
                    return False
            enable_source(chat)
            return True
        async def resolver(link):
            ent=await readers[0].client.get_entity(link.peer)
            chat=utils.get_peer_id(ent)
            if chat in (dest,control_chat) or not await check_source(chat):
                raise StateError("Source not authorized")
            return chat,await readers[0].get_messages(chat,ids=link.message_id)
        control=Control(db,chat_id=control_chat,admins=admins,destination_id=dest,
            resolver=resolver,check_source=check_source,notify_scan=scanner.notify,resume=supervisor.resume)
        control_api=BotAPI(tokens[3])
        log(stage="control",transport="bot_api")
        async def control_poll():
            if cooldown(db):
                return None
            row=db.conn.execute("SELECT value FROM scanner_control WHERE key='control_update_offset'").fetchone()
            offset=int(row[0]) if row else 0
            updates=await asyncio.to_thread(control_api.call,"getUpdates",offset=offset,timeout=20,
                allowed_updates=json.dumps(["message"]))
            for item in updates:
                msg=item.get("message") or {}
                chat=msg.get("chat",{}).get("id")
                sender=msg.get("from",{}).get("id")
                text=msg.get("text","").strip()
                if chat==control_chat and sender in admins and text.startswith(("/","https://t.me/")):
                    if text.startswith("/"):
                        head,*rest=text.split(maxsplit=1)
                        text=head.split("@",1)[0]+(" "+rest[0] if rest else "")
                    reply=await control.handle(chat,sender,msg["message_id"],text)
                    if reply:
                        await asyncio.to_thread(control_api.call,"sendMessage",chat_id=chat,text=reply)
                with db.tx():
                    db.conn.execute("INSERT INTO scanner_control VALUES('control_update_offset',?) ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)",(item["update_id"]+1,))
        # Only successful inventory opens the duplicate gate. A bad caption is
        # not silently promoted to a verified historical Part.
        if result.complete and name_ready(db,dest) and wanted("operator_upload"):
            set_publish_enabled(db,dest,True)
        if not wanted("operator_paused") and not db.conn.execute("SELECT 1 FROM incidents WHERE resolved=0").fetchone():
            supervisor.resume()
        with db.tx():
            db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES('production_started',1)")
        log(state="started",structural_auto=structural,caption_duplicate_cleanup=caption_duplicates,**stat(db,dest))
        async def worker(name,operation,idle):
            supervisor.expect(name,86400)
            while True:
                try:
                    supervisor.heartbeat(name)
                    result=await operation()
                    supervisor.heartbeat(name,"idle")
                    if result not in (None,False,{},[]):
                        log(worker=name,result=str(result)[:300])
                except asyncio.CancelledError: raise
                except Exception as exc:
                    record_flood(db,exc)
                    log(worker=name,error=diagnostic_reason(exc))
                    await asyncio.sleep(15)
                await asyncio.sleep(max(idle,cooldown(db)) if name.startswith(("reader","publisher")) else idle)
        local_lock=asyncio.Lock()
        async def process():
            def job():
                own=StateV2(data/"state-v2.sqlite3")
                try: return Processor(own,incoming,work,preserve_archive=True,destination_id=dest).run_once()
                finally: own.close()
            async with local_lock:
                return await asyncio.to_thread(job)
        async def clean():
            def job():
                own=StateV2(data/"state-v2.sqlite3")
                try: return Cleanup(own,incoming,work,dest,enabled=True,caption_duplicates=caption_duplicates).run_once()
                finally: own.close()
            async with local_lock:
                result=await asyncio.to_thread(job)
            return len(result) or None
        async def export_held():
            if not db.conn.execute("SELECT 1 FROM jobs WHERE state='held'").fetchone() and not unsettled():
                return None
            if not db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]:
                supervisor.pause()
            try:
                for _ in range(60):
                    if not (db.conn.execute("SELECT 1 FROM jobs WHERE state='active'").fetchone()
                        or db.conn.execute("SELECT 1 FROM publish_attempts WHERE stage IN ('preparing','sending')").fetchone()
                        or db.conn.execute("SELECT 1 FROM update_requests WHERE state IN ('preparing','sending')").fetchone()):
                        break
                    await asyncio.sleep(5)
                else:
                    return "held_export_deferred_active_work"
                def export():
                    own=StateV2(data/"state-v2.sqlite3")
                    try: return len(HeldExporter(own,incoming,work,held).run_once())
                    finally: own.close()
                async with local_lock:
                    return await asyncio.to_thread(export)
            finally:
                if not wanted("operator_paused") and not db.conn.execute("SELECT 1 FROM incidents WHERE resolved=0").fetchone():
                    supervisor.resume()
        inventory_busy=False
        async def retry_inventory():
            nonlocal inventory_busy
            if inventory_busy or _inventory_ready(db,dest) or unsettled() or cooldown(db):
                return None
            inventory_busy=True
            try:
                return await retry_inventory_batch()
            finally:
                inventory_busy=False
        async def retry_inventory_batch():
            # Keep the publishing gate strict; source downloads and processing
            # do not depend on historical caption completeness.
            if not name_ready(db,dest):
                with db.tx(): db.conn.execute("UPDATE publish_policy SET enabled=0")
            last=db.conn.execute("SELECT value FROM scanner_control WHERE key='inventory_retry_cursor'").fetchone()
            cursor=int(last[0]) if last else 0
            rows=db.conn.execute("SELECT message_id FROM inventory_unresolved WHERE destination_id=? AND message_id>? ORDER BY message_id LIMIT 100",(dest,cursor)).fetchall()
            if not rows:
                with db.tx(): db.conn.execute("INSERT INTO scanner_control VALUES('inventory_retry_cursor',0) ON CONFLICT(key) DO UPDATE SET value=0")
                rows=db.conn.execute("SELECT message_id FROM inventory_unresolved WHERE destination_id=? ORDER BY message_id LIMIT 100",(dest,)).fetchall()
            for row in rows:
                try:
                    await inventory.retry_unresolved(dest,row[0])
                except StateError as exc:
                    log(worker="inventory_retry",message_id=row[0],error=diagnostic_reason(exc))
                with db.tx():
                    db.conn.execute("INSERT INTO scanner_control VALUES('inventory_retry_cursor',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(row[0],))
            result=await catchup()
            if name_ready(db,dest) and wanted("operator_upload"):
                set_publish_enabled(db,dest,True)
            reasons={r[0]:r[1] for r in db.conn.execute("SELECT reason,count(*) FROM inventory_unresolved WHERE destination_id=? GROUP BY reason",(dest,))}
            return {"cursor":result.cursor,"complete":result.complete,"unresolved":result.unresolved,"reasons":reasons}
        async def filename_index():
            if name_ready(db,dest) or unsettled() or cooldown(db):
                return None
            if await index_filenames(db,readers[0],dest,lambda c,s:log(worker="filename_index",cursor=c,snapshot=s)):
                if wanted("operator_upload"):
                    set_publish_enabled(db,dest,True)
                return "complete"
            return "catchup_required"
        async def send(p,u):
            # Reconcile at most one pending request per cycle before admitting new ones.
            for table,field,adapter in (("publish_attempts","stage",p),("update_requests","state",u)):
                row=db.conn.execute(f"SELECT token FROM {table} WHERE slot=? AND {field}='ambiguous' ORDER BY token LIMIT 1",(p.slot,)).fetchone()
                if row and not cooldown(db):
                    await adapter.reconcile(row[0])
            if inventory_busy or not name_ready(db,dest):
                return None
            outcome=await u.run_once()
            if inventory_busy:
                return outcome
            return outcome if outcome is not None else await p.run_once()
        async def download(manager):
            return await manager.run_once()
        managers=[DownloadManager(db,readers[i],incoming) for i in (0,1,1)]
        seen=set()
        async def volumes():
            if not cooldown(db) and not wanted("operator_paused"):
                await plan_observed(db,managers[0],readers[0],seen)
        async def report():
            stale=supervisor.watchdog()
            if stale: log(worker="watchdog",stale=stale)
            status=stat(db,dest)
            log(worker="status",**status)
            if status["unresolved"]:
                log(worker="inventory_gaps",reasons={r[0]:r[1] for r in db.conn.execute("SELECT reason,count(*) FROM inventory_unresolved WHERE destination_id=? GROUP BY reason",(dest,))})
            if not cooldown(db):
                await asyncio.to_thread(control_api.call,"sendMessage",chat_id=control_chat,text="OUMIJIA V2\n"+control.status())
        async def backup():
            await asyncio.to_thread(local_backup,data)
        # Source event only wakes the metadata scanner; no cursor updates from events.
        @clients[0].on(events.NewMessage(incoming=True))
        async def wake(event):
            if event.chat_id in readers[0].source_chats:
                scanner.notify()
        tasks.append(asyncio.create_task(scanner.run(poll_seconds=86400),name="scanner"))
        for i,m in enumerate(managers,1):
            tasks.append(asyncio.create_task(worker(f"reader{i}",lambda m=m:download(m),2)))
        tasks.append(asyncio.create_task(worker("processor",process,1)))
        for i,(p,u) in enumerate(zip(publishers,updates),1):
            tasks.append(asyncio.create_task(worker(f"publisher{i}",lambda p=p,u=u:send(p,u),3)))
        tasks.extend([asyncio.create_task(worker("cleanup",clean,10)),
            asyncio.create_task(worker("volumes",volumes,300)),
            asyncio.create_task(worker("status",report,900)),
            asyncio.create_task(worker("backup",backup,3600)),
            asyncio.create_task(worker("held_export",export_held,3600)),
            asyncio.create_task(worker("inventory_retry",retry_inventory,60)),
            asyncio.create_task(worker("filename_index",filename_index,60)),
            asyncio.create_task(worker("control",control_poll,1))])
        await asyncio.gather(*tasks)
    finally:
        for task in tasks: task.cancel()
        if tasks: await asyncio.gather(*tasks,return_exceptions=True)
        for c in reversed(clients):
            try: await c.disconnect()
            except Exception: pass

def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("telethon").setLevel(logging.ERROR)
    data,_,_=configuration(1)
    with InstanceLock(data/"edzbot.lock"),InstanceLock(data/"runtime.lock") as owner:
        db=StateV2(data/"state-v2.sqlite3")
        try:
            if cooldown(db):
                log(state="cooldown",seconds=round(cooldown(db)))
                time.sleep(cooldown(db))
            asyncio.run(run(db,data,owner))
        except KeyboardInterrupt: pass
        except Exception as exc:
            record_flood(db,exc)
            log(state="stopped",error=diagnostic_reason(exc),frames=[
                {"file":Path(f.filename).name,"line":f.lineno,"function":f.name}
                for f in traceback.extract_tb(exc.__traceback__)[-6:]])
            time.sleep(max(30,min(3600,cooldown(db))))
            raise SystemExit(1) from None
        finally: db.close()

if __name__=="__main__":
    main()
