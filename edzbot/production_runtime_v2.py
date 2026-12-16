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
from .download_manager import DownloadManager
from .processor_v2 import Processor
from .publisher_v2 import Publisher, set_publish_enabled, _inventory_ready, publication_in_flight
from .publisher_v4 import AckQueue, VerificationWorker, Dispatcher, PublisherLane, RecoveryWorker
from .retire_unproven_v1 import retire_once
from .rate_v4 import RatePolicy, SlotGap
from .adaptive_rate_v23 import AdaptiveRatePolicy
from .upload_timing_v24 import PersonalGap, AckRatePolicy
from .ack_commit_v24 import initialize as initialize_ack, stats as ack_stats
from .proof_checkpoint_v12 import ProofCheckpoints
from .receipt_writer_v14 import ReceiptWriter
from .update_publisher import UpdatePublisher
from .cleanup_v2 import Cleanup, CleanupCursor
from .scratch_cleanup import ScratchCleaner, ScratchCursor
from .control_v2 import Control
from .control_dashboard_v2 import Dashboard, ControlUI
from .control_report_v26 import PeriodicControlReport
from .held_export import HeldExporter
from .held_policy_v20 import configuration as held_configuration, describe as describe_held
from .telegram_publish_transport_v2 import TelegramPublisherTransport, SendPacer
from .bot_api_runtime_v2 import BotAPIPublisher, BotAPI
from .volume_runtime_v2 import plan_observed
from .limits_v2 import GIB, RESERVE, PROCESS_HEADROOM
from .disk_admission_v18 import snapshot as disk_admission_snapshot
from .performance_v18 import Profiler
from .shutdown_v18 import Shutdown, supervise_startup, drain_workers
from .filename_inventory_v2 import index_filenames, name_ready, reuse_part_inventory, record_name

def log(**fields):
    print(json.dumps({"ts":time.time(),**fields},ensure_ascii=False),flush=True)

def cooldown(db):
    r=db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
    return max(0,r[0]-time.time()) if r else 0

def stat(db,dest):
    free=__import__("shutil").disk_usage("/data").free
    return {"queue":{f"{r[0]}:{r[1]}":r[2] for r in db.conn.execute("SELECT stage,state,count(*) FROM jobs GROUP BY stage,state")},
        "parts":db.conn.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=? AND part_key NOT LIKE '@edz-file:%'",(dest,)).fetchone()[0],
        "filenames":db.conn.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=? AND part_key LIKE '@edz-file:%'",(dest,)).fetchone()[0],
        "filename_ready":name_ready(db,dest),
        "posted":db.conn.execute("SELECT count(*) FROM publish WHERE state='posted'").fetchone()[0],
        "ambiguous":db.conn.execute("SELECT count(*) FROM publish WHERE state='ambiguous'").fetchone()[0],
        "unresolved":db.conn.execute("""SELECT count(*) FROM caption_fill_queue q WHERE q.destination_id=? AND q.state='queued'
            AND NOT EXISTS(SELECT 1 FROM receipts r WHERE r.destination_id=q.destination_id AND r.message_id=q.message_id AND r.part_key LIKE '@edz-file:%')""",(dest,)).fetchone()[0],
        "paused":bool(db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]),
        "upload":bool(db.conn.execute("SELECT enabled FROM publish_policy").fetchone()[0]),
        "free_gib":round(free/GIB,2),
        "disk_admission_v18":disk_admission_snapshot(db,free)}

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

async def run(db,data,owner,stop=None):
    stop=stop if stop is not None else Shutdown()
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
        ack_mode=os.getenv("EDZ_ACK_COMMIT_V24","false").lower()=="true"
        if ack_mode:
            initialize_ack(db)
        slot_gap=(PersonalGap(db,os.getenv("EDZ_BOT_INTERVAL_SECONDS","0.5")) if ack_mode
                  else SlotGap(float(os.getenv("EDZ_BOT_INTERVAL_SECONDS","0.5"))))
        adaptive_rate=not ack_mode and os.getenv("EDZ_UPLOAD_ADAPTIVE_V23","false").lower()=="true"
        configured_min=float(os.getenv("EDZ_MIN_SEND_INTERVAL_SECONDS","12"))
        rate_class=AckRatePolicy if ack_mode else (AdaptiveRatePolicy if adaptive_rate else RatePolicy)
        rate=rate_class(db,default=float(os.getenv("EDZ_SEND_INTERVAL_SECONDS","12")),
            minimum=configured_min,slot_gap=slot_gap)
        log(stage="adaptive_rate_v23",enabled=adaptive_rate,minimum=rate.minimum,
            shared_destination_guard=not ack_mode,
            interval=rate.interval if not ack_mode else None)
        log(stage="slot_gap_v11",seconds=slot_gap.interval,shared_destination_guard=not ack_mode)
        buffered=os.getenv('EDZ_BUFFERED_PUBLISH','false').lower()=='true'
        flow_control=os.getenv("EDZ_FLOW_CONTROL_V16","true").lower()=="true"
        # At the actual post admission gate also honor local proof hold.
        pacer=SendPacer(db,rate.interval,destination=dest,policy=rate,
            buffered=buffered and not flow_control,independent_slots=ack_mode)
        fast_path=os.getenv('EDZ_FAST_PATH','false').lower()=='true'
        hash_proof=os.getenv('EDZ_HASH_PROOF','false').lower()=='true'
        log(stage="hash_proof_v6",enabled=hash_proof)
        proof_checkpoints=ProofCheckpoints(db) if hash_proof and os.getenv("EDZ_PROOF_CHECKPOINT_V12","true").lower()=="true" else None
        log(stage="proof_checkpoint_v12",enabled=proof_checkpoints is not None)
        dispatch=os.getenv("EDZ_DISPATCH_V10","true").lower()=="true"
        independent=os.getenv("EDZ_INDEPENDENT_PIPELINE_V13","true").lower()=="true"
        recovery=independent and os.getenv("EDZ_RECOVERY_QUEUE_V15","true").lower()=="true"
        sliced=recovery and proof_checkpoints is not None and os.getenv("EDZ_SLICED_PROOF_V17","true").lower()=="true"
        queue_files=int(os.getenv('EDZ_ACK_QUEUE_MAX_FILES','64' if buffered else '8'))
        queue_gib=float(os.getenv('EDZ_ACK_QUEUE_MAX_GB','4' if buffered else '2'))
        if not 1<=queue_files<=1024 or not 0.1<=queue_gib<=64:
            raise StateError('Invalid ACK queue limits')
        queue=AckQueue(db,max_files=queue_files,
                       max_bytes=int(queue_gib*GIB),buffered=buffered,dispatcher=dispatch,recovery=recovery,flow_control=flow_control,sliced=sliced)
        log(stage="sliced_proof_v17",enabled=sliced,hash_rpc_budget=8,
            small_mib=1,large_above_mib=10,weights=[2,1,1])
        log(stage="flow_control_v16",enabled=flow_control,high_water=0.75,low_water=0.5,
            hold_new_uploads_during_proof_wait=True,hold_new_shared_reader_downloads=True)
        log(stage="recovery_queue_v15",enabled=recovery,interval=300,
            shared_capacity=True,shared_rate_guard=True,**queue.recovery_stats())
        log(stage="buffered_publish_v7",enabled=buffered,max_files=queue.max_files,max_bytes=queue.max_bytes)
        log(stage='publisher_v4',shared_interval_enabled=not ack_mode,
            interval=pacer.interval if not ack_mode else None,
            verify_max_files=queue.max_files,verify_max_bytes=queue.max_bytes)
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
                adapters.append((TelegramPublisherTransport(bot,peer,readers[1],dest,pacer,fast_path=fast_path,hash_proof=hash_proof,proof_checkpoints=proof_checkpoints,
                    snapshot_tail=flow_control),2*GIB))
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
            structural_auto=structural,preserve_archive=True,filename_only=True,ack_queue=queue,ack_commit=ack_mode) for i,(adapter,cap) in enumerate(adapters,1)]
        log(stage='ack_commit_v24',enabled=ack_mode,shared_destination_guard=not ack_mode,personal_gap=slot_gap.interval)
        updates=[UpdatePublisher(p) for p in publishers]
        verifier=VerificationWorker(queue,publishers)
        log(stage="independent_pipeline_v13",enabled=independent,slots=4,
            shared_destination_guard=not ack_mode,shared_reader_proof_lock=True,
            targeted_cleanup=True,maintenance_cleanup=True)
        dispatcher=Dispatcher(queue,publishers) if dispatch else None
        log(stage="dispatch_v10",enabled=dispatch,depth_per_slot=4)
        supervisor=Supervisor(db,owner)
        cleanup=Cleanup(db,incoming,work,dest,enabled=True,caption_duplicates=caption_duplicates,filename_only=True)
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
        # Reconcile durable uncertain requests in the publisher workers,
        # rather than blocking startup on all historical attempts.
        def unsettled():
            return bool(db.conn.execute("SELECT 1 FROM publish WHERE state IN ('claimed','ambiguous')").fetchone()
                or db.conn.execute("SELECT 1 FROM update_requests WHERE state IN ('preparing','sending','ambiguous')").fetchone())
        # Old caption errors are retained as historical diagnostics only.
        # Targeted optional caption maintenance must not gate publication.
        reused=reuse_part_inventory(db,dest)
        if reused is not None:
            log(worker="filename_index",state="reused_sqlite",**reused)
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
            resolver=resolver,check_source=check_source,notify_scan=scanner.notify,resume=supervisor.resume,rate_policy=rate,performance=queue.stats)
        control_api=BotAPI(tokens[3])
        dashboard=Dashboard(control,data,started_at=time.time(),send_interval=pacer.interval,structural_auto=structural,rate_policy=rate)
        control_ui=ControlUI(control,dashboard,control_api)
        control_report=PeriodicControlReport(db,control_ui.show,lambda:cooldown(db))
        log(stage="control",transport="bot_api",interface="control_center_v1")
        async def control_poll():
            if cooldown(db):
                return None
            row=db.conn.execute("SELECT value FROM scanner_control WHERE key='control_update_offset'").fetchone()
            offset=int(row[0]) if row else 0
            updates=await asyncio.to_thread(control_api.call,"getUpdates",offset=offset,timeout=20,
                allowed_updates=json.dumps(["message","callback_query"]))
            for item in updates:
                if stop.requested: break
                await control_ui.handle_update(item)
                with db.tx():
                    db.conn.execute("INSERT INTO scanner_control VALUES('control_update_offset',?) ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)",(item["update_id"]+1,))
        # Only successful inventory opens the duplicate gate. A bad caption is
        # not silently promoted to a verified historical Part.
        if name_ready(db,dest) and wanted("operator_upload"):
            set_publish_enabled(db,dest,True)
        if not wanted("operator_paused") and not db.conn.execute("SELECT 1 FROM incidents WHERE resolved=0").fetchone():
            supervisor.resume()
        with db.tx():
            db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES('production_started',1)")
        log(state="started",structural_auto=structural,caption_duplicate_cleanup=caption_duplicates,**stat(db,dest))
        profiler=Profiler(os.getenv("EDZ_PERFORMANCE_V18","false").lower()=="true")
        log(stage="performance_v18",enabled=profiler.enabled)
        async def worker(name,operation,idle):
            supervisor.expect(name,86400)
            while not stop.requested:
                result=None
                try:
                    supervisor.heartbeat(name)
                    result=await profiler.run(name,operation)
                    supervisor.heartbeat(name,"idle")
                    if result not in (None,False,{},[]):
                        log(worker=name,result=str(result)[:300])
                except asyncio.CancelledError: raise
                except Exception as exc:
                    # Log safe SQLite details instead of hiding lock/I/O errors.
                    fields={"worker":name,"error":diagnostic_reason(exc)}
                    if isinstance(exc,sqlite3.Error):
                        fields["sqlite_error"]=getattr(exc,"sqlite_errorname","UNKNOWN")
                        fields["sqlite_code"]=getattr(exc,"sqlite_errorcode",None)
                        fields["detail"]=str(exc)[:240]
                    log(**fields)
                    try:
                        record_flood(db,exc)
                    except sqlite3.Error as write_error:
                        log(worker=name,error="FLOOD_STATE_WRITE_FAILED",sqlite_error=getattr(write_error,"sqlite_errorname","UNKNOWN"))
                    await stop.sleep(15)
                if stop.requested: break
                if name.startswith('publisher') and result in ('awaiting_verification','posted_ack') and not cooldown(db):
                    # Yield fairly but do not impose another three-second delay after ACK.
                    await asyncio.sleep(0)
                elif name.startswith('verifier') and result in ('posted','buffered','proof_yield') and not cooldown(db):
                    await asyncio.sleep(0)
                elif name=='verifier' and result is None and not cooldown(db):
                    queue.wake.clear()
                    if queue.due() is None:
                        try: await asyncio.wait_for(queue.wake.wait(),1)
                        except TimeoutError: pass
                else:
                    await stop.sleep(max(idle,cooldown(db)) if name.startswith(('reader','publisher','verifier','reconciler')) else idle)
        local_lock=profiler.lock("local")
        sliced_cleanup=os.getenv("EDZ_CLEANUP_SLICE_V19","false").lower()=="true"
        cleanup_cursor=CleanupCursor()
        scratch_cursor=ScratchCursor()
        log(stage="cleanup_slice_v19",enabled=sliced_cleanup,scan_limit=64,
            scratch_scan_limit=16,soft_seconds=2.0,scratch_cleaned_only=sliced_cleanup)
        async def process():
            if not name_ready(db,dest):
                return None
            def job():
                own=StateV2(data/"state-v2.sqlite3")
                try: return Processor(own,incoming,work,preserve_archive=True,destination_id=dest,direct_drain=True).run_once()
                finally: own.close()
            async with local_lock:
                if stop.requested: return None
                return await asyncio.to_thread(job)
        async def clean():
            if not name_ready(db,dest):
                return None
            def job():
                own=StateV2(data/"state-v2.sqlite3")
                try:
                    cleaner=Cleanup(own,incoming,work,dest,enabled=True,caption_duplicates=caption_duplicates,filename_only=True)
                    return cleaner.run_slice(cleanup_cursor) if sliced_cleanup else cleaner.run_once()
                finally: own.close()
            async with local_lock:
                if stop.requested: return None
                result=await asyncio.to_thread(job)
            return len(result) or None
        async def clean_scratch():
            if not name_ready(db,dest):
                return None
            def job():
                own=StateV2(data/"state-v2.sqlite3")
                try:
                    return ScratchCleaner(own,work,enabled=True,cleaned_only=True).sweep_slice(scratch_cursor)
                finally: own.close()
            async with local_lock:
                if stop.requested: return None
                result=await asyncio.to_thread(job)
            return len(result) or None
        async def clean_owned(slot,path):
            if not name_ready(db,dest):
                return
            def job():
                own=StateV2(data/"state-v2.sqlite3")
                try:
                    # Recheck durable ownership in the connection doing the
                    # deletion; same path may have multiple references.
                    row=own.conn.execute("""SELECT 1 FROM publish p
                        JOIN publish_attempts a USING(token) JOIN outputs o ON o.id=p.output_id
                        WHERE a.slot=? AND a.stage='posted' AND p.state='posted'
                        AND p.destination_id=? AND o.path=?""",(slot,dest,path)).fetchone()
                    if row is None:
                        return "blocked"
                    return Cleanup(own,incoming,work,dest,enabled=True,
                        caption_duplicates=caption_duplicates,filename_only=True).clean(path)
                except (OSError,ValueError,StateError):
                    return "deferred"
                finally:
                    own.close()
            async with local_lock:
                if stop.requested: return None
                result=await asyncio.to_thread(job)
            log(worker=f"cleanup{slot}",result=result)
        # Receipt writer owns only final positive confirmation commits.
        # Claim, ACK, cooldown and cleanup-journal transactions stay immediate.
        receipt_writer=None
        cleanup_queues={p.slot:asyncio.Queue(maxsize=64) for p in publishers}
        def notify_cleanup(slot,path):
            try:
                cleanup_queues[slot].put_nowait(path)
            except asyncio.QueueFull:
                log(worker=f"cleanup{slot}",result="maintenance_fallback")
        if ack_mode:
            for p in publishers:
                p.on_ack=notify_cleanup
        async def clean_committed(slot):
            try:
                path=await asyncio.wait_for(cleanup_queues[slot].get(),1)
            except TimeoutError:
                return None
            await clean_owned(slot,path)
        if independent and os.getenv("EDZ_RECEIPT_WRITER_V14","true").lower()=="true":
            receipt_writer=ReceiptWriter(db,publishers,data/"receipt-spool-v14",notify_cleanup)
        log(stage="receipt_writer_v14",enabled=receipt_writer is not None,
            capacity=256,batch_size=20,flush_seconds=0.5,scope="verified_receipts",
            pending=len(receipt_writer.pending) if receipt_writer else 0)
        held_mode,held_quota=held_configuration()
        log(stage="held_policy_v20",mode=held_mode,quota_bytes=held_quota)
        async def export_held():
            if held_mode=="off":
                return None
            if held_mode=="metadata":
                log(stage="held_metadata_v20",**describe_held(db))
                return None
            if not name_ready(db,dest):
                return None
            if not db.conn.execute("SELECT 1 FROM jobs WHERE state='held'").fetchone() and not unsettled():
                return None
            if not db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]:
                supervisor.pause()
            try:
                for _ in range(60):
                    if stop.requested: return None
                    if not (db.conn.execute("SELECT 1 FROM jobs WHERE state='active'").fetchone()
                        or db.conn.execute("SELECT 1 FROM publish_attempts WHERE stage IN ('preparing','sending')").fetchone()
                        or db.conn.execute("SELECT 1 FROM update_requests WHERE state IN ('preparing','sending')").fetchone()):
                        break
                    await stop.sleep(5)
                else:
                    return "held_export_deferred_active_work"
                def export():
                    own=StateV2(data/"state-v2.sqlite3")
                    try: return len(HeldExporter(own,incoming,work,held,reserve_bytes=max(20*GIB,RESERVE),quota_bytes=held_quota).run_once())
                    finally: own.close()
                async with local_lock:
                    if stop.requested: return None
                    return await asyncio.to_thread(export)
            finally:
                if not stop.requested and not wanted("operator_paused") and not db.conn.execute("SELECT 1 FROM incidents WHERE resolved=0").fetchone():
                    supervisor.resume()
        inventory_busy=False
        async def filename_index():
            nonlocal inventory_busy
            if name_ready(db,dest) or publication_in_flight(db) or cooldown(db):
                return None
            inventory_busy=True
            try:
                if reused is not None:
                    # Only unresolved old messages need actual file metadata.
                    boundary=reused["boundary"]
                    rows=db.conn.execute("""SELECT q.message_id FROM caption_fill_queue q
                        WHERE q.destination_id=? AND q.state='queued' AND q.message_id<=?
                        AND NOT EXISTS(SELECT 1 FROM receipts n WHERE n.destination_id=q.destination_id
                            AND n.message_id=q.message_id AND n.part_key LIKE '@edz-file:%')
                        ORDER BY q.message_id LIMIT 100""",(dest,boundary)).fetchall()
                    for row in rows:
                        msg=await readers[0].get_messages(dest,ids=row[0])
                        name=getattr(getattr(msg,"file",None),"name",None)
                        with db.tx():
                            if msg is not None and getattr(msg,"document",None) and isinstance(name,str) and name.lower().endswith(".edz"):
                                record_name(db,dest,row[0],name)
                                if (msg.raw_text or "").strip():
                                    db.conn.execute("UPDATE caption_fill_queue SET state='done' WHERE destination_id=? AND message_id=?",(dest,row[0]))
                            else:
                                db.conn.execute("UPDATE caption_fill_queue SET state='done',reason='not_edz_or_missing' WHERE destination_id=? AND message_id=?",(dest,row[0]))
                    if rows:
                        return {"targeted_messages":len(rows),"boundary":boundary}
                    with db.tx():
                        db.conn.execute("UPDATE filename_inventory SET cursor=MAX(cursor,?) WHERE destination_id=?",(boundary,dest))
                if await index_filenames(db,readers[0],dest,lambda c,s:log(worker="filename_index",cursor=c,snapshot=s)):
                    if wanted("operator_upload"):
                        set_publish_enabled(db,dest,True)
                    return "complete"
                return "catchup_required"
            finally:
                inventory_busy=False
        async def fill_caption():
            if not name_ready(db,dest) or inventory_busy or cooldown(db):
                return None
            row=db.conn.execute("SELECT message_id FROM caption_fill_queue WHERE destination_id=? AND state='queued' ORDER BY message_id LIMIT 1",(dest,)).fetchone()
            if row is None:
                return None
            mid=row[0]
            msg=await readers[0].get_messages(dest,ids=mid)
            name=getattr(getattr(msg,"file",None),"name",None)
            state,reason="done",None
            if msg is not None and getattr(msg,"document",None) and isinstance(name,str) and name.lower().endswith(".edz") and not (msg.raw_text or "").strip():
                caption="EPLAN EDZ\nPart: "+name[:-4]+"\nFile: "+name
                # Only edit a missing caption, never replace existing descriptions.
                try:
                    await asyncio.wait_for(readers[0].client.edit_message(dest,mid,caption,parse_mode=None),60)
                except Exception as exc:
                    if type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError"):
                        raise
                    state,reason="held",type(exc).__name__
            with db.tx():
                db.conn.execute("UPDATE caption_fill_queue SET state=?,reason=? WHERE destination_id=? AND message_id=?",(state,reason,dest,mid))
            return {"message_id":mid,"state":state,"reason":reason}
        # Read-only verification/reconciliation no longer occupies send slots.
        # Serialize the two ordinary remote proof workers; manual updates retain
        # their original conservative synchronous path.
        next_reconcile={slot:time.monotonic()+(slot-1)*75 for slot in range(1,5)}
        verify_lock=profiler.lock("verify")
        async def verify_pending():
            if cooldown(db) or queue.proof_delay():
                return None
            async with verify_lock:
                if cooldown(db) or queue.proof_delay():
                    return None
                return await verifier.run_once()
        async def reconcile_updates():
            # Independent of the V4 ACK queue: update_requests must not starve.
            for p,u in zip(publishers,updates):
                if time.monotonic()<next_reconcile[p.slot]:
                    continue
                next_reconcile[p.slot]=time.monotonic()+300
                async with verify_lock:
                    if cooldown(db) or queue.proof_delay():
                        return None
                    row=db.conn.execute("SELECT token FROM update_requests WHERE slot=? AND state='ambiguous' ORDER BY token LIMIT 1",(p.slot,)).fetchone()
                    if row:
                        before=queue._value("flood_until")
                        await u.reconcile(row[0])
                        after=queue._value("flood_until")
                        if after>before:
                            with db.tx(): queue.note_proof_flood(after)
        async def reconcile_pending():
            await reconcile_updates()
            if cooldown(db) or queue.proof_delay():
                return None
            # Drain durable V4 work first, including interrupted pre-ACK sends.
            # Do not retry a negative lookup by sending again.
            async with verify_lock:
                if cooldown(db) or queue.proof_delay() or queue.due() is not None:
                    return None
                row=None if independent else queue.due_unknown()
                if row:
                    outcome=await publishers[row["slot"]-1].reconcile(row["token"])
                    if outcome!="posted":
                        queue.defer(row["token"],row["failures"])
                    return outcome
                if queue._usage()[0]:
                    return None
            for p in publishers:
                if time.monotonic()<next_reconcile[p.slot]:
                    continue
                next_reconcile[p.slot]=time.monotonic()+300
                async with verify_lock:
                    if cooldown(db) or queue.proof_delay() or queue._usage()[0]:
                        return None
                    row=None if recovery else db.conn.execute("""SELECT a.token FROM publish_attempts a JOIN publish p USING(token)
                        WHERE a.slot=? AND a.stage='ambiguous'
                        AND NOT EXISTS(SELECT 1 FROM publisher_v4_queue q WHERE q.token=a.token)
                        AND NOT EXISTS(SELECT 1 FROM retired_unproven r WHERE r.token=a.token)
                        ORDER BY p.updated_at,a.token LIMIT 1""",(p.slot,)).fetchone()
                    if row:
                        outcome=await p.reconcile(row[0])
                        log(worker="reconcile",slot=p.slot,result=outcome)
        # v21: retire provably unproven ambiguous tokens so they stop occupying
        # ACK-queue capacity. Reversible marker; never deletes or resends.
        async def retire_unproven():
            if cooldown(db) or queue.proof_delay():
                return None
            n=retire_once(db, min_age=1800, max_per_tick=32,
                journal_path=str(data/'backups'/'retired-unproven.jsonl'))
            return {'retired':n} if n else None
        async def send(p,u):
            return await slot_gap.run(p.slot,lambda:send_once(p,u))
        async def send_once(p,u):
            if inventory_busy or not name_ready(db,dest) or cooldown(db) or queue.send_held():
                return None
            # Manual updates still require synchronous proof. Do not run them
            # during a proof hold; normal bounded uploads may proceed.
            if queue.proof_delay():
                return await p.run_once()
            before=queue._value("flood_until")
            outcome=await u.run_once()
            after=queue._value("flood_until")
            if outcome=="ambiguous" and after>before:
                with db.tx(): queue.note_proof_flood(after)
            if inventory_busy:
                return outcome
            return outcome if outcome is not None else await p.run_once()
        async def download(manager):
            if manager.adapter is readers[1] and queue.reader_held():
                return None
            return await manager.run_once()
        managers=[DownloadManager(db,readers[i],incoming) for i in (0,1,1)]
        seen=set()
        async def volumes():
            if not cooldown(db) and not wanted("operator_paused"):
                await plan_observed(db,managers[0],readers[0],seen)
        async def dispatch_tick():
            if dispatcher is not None and not inventory_busy and not cooldown(db):
                return dispatcher.fill() or None
        async def rate_tick():
            return rate.tick(queue)
        async def report():
            stale=supervisor.watchdog()
            if stale: log(worker="watchdog",stale=stale)
            status=stat(db,dest)
            log(worker="status",v11_bot_gap_seconds=slot_gap.interval,**status,**queue.stats())
            if ack_mode:
                n,b=ack_stats(db,time.time())
                log(worker="ack_commit_v24",ack_posted_1h=n,ack_bytes_1h=b,personal_gap=slot_gap.interval)
            if adaptive_rate:
                log(worker="adaptive_rate_v23",decision=rate.last_decision,interval=rate.interval,
                    target=rate._bound(rate._get("v4_target")),**{"sample":rate.last_sample})
            log(worker="caption_fill_status",counts={r[0]:r[1] for r in db.conn.execute("SELECT state,count(*) FROM caption_fill_queue GROUP BY state")})
        async def performance_report():
            log(worker="performance_v18",**profiler.snapshot())
        async def backup():
            await asyncio.to_thread(local_backup,data)
        # Source event only wakes the metadata scanner; no cursor updates from events.
        @clients[0].on(events.NewMessage(incoming=True))
        async def wake(event):
            if event.chat_id in readers[0].source_chats:
                scanner.notify()
        scanner_task=asyncio.create_task(scanner.run(poll_seconds=86400),name="scanner")
        tasks.append(scanner_task)
        for i,m in enumerate(managers,1):
            tasks.append(asyncio.create_task(worker(f"reader{i}",lambda m=m:download(m),2)))
        tasks.append(asyncio.create_task(worker("processor",process,1)))
        for i,(p,u) in enumerate(zip(publishers,updates),1):
            tasks.append(asyncio.create_task(worker(f"publisher{i}",lambda p=p,u=u:send(p,u),1)))
        if independent:
            for p in publishers:
                lane=PublisherLane(queue,p,verify_lock,clean_owned,writer=receipt_writer)
                tasks.append(asyncio.create_task(worker(f"verifier{p.slot}",lane.run_once,1)))
                if receipt_writer is not None or ack_mode:
                    tasks.append(asyncio.create_task(worker(f"cleanup_lane{p.slot}",lambda slot=p.slot:clean_committed(slot),0)))
            if receipt_writer is not None:
                tasks.append(asyncio.create_task(worker("receipt_writer",receipt_writer.run_once,0)))
            if recovery:
                recovery_worker=RecoveryWorker(queue,publishers,verify_lock,clean_owned,writer=receipt_writer)
                tasks.append(asyncio.create_task(worker("reconciler_v15",recovery_worker.run_once,5)))
        else:
            tasks.append(asyncio.create_task(worker("verifier",verify_pending,1)))
        tasks.extend([asyncio.create_task(worker("dispatcher",dispatch_tick,1)),
            asyncio.create_task(worker("rate",rate_tick,5)),
            asyncio.create_task(worker("retire_unproven",retire_unproven,60)),
            asyncio.create_task(worker("reconciler",reconcile_pending,5)),
            asyncio.create_task(worker("cleanup",clean,1 if sliced_cleanup else 10)),
            asyncio.create_task(worker("volumes",volumes,300)),
            asyncio.create_task(worker("status",report,900)),
            asyncio.create_task(worker("control_report",control_report.run_once,60)),
            asyncio.create_task(worker("backup",backup,3600)),
            asyncio.create_task(worker("held_export",export_held,3600)),
            asyncio.create_task(worker("caption_fill",fill_caption,10)),
            asyncio.create_task(worker("filename_index",filename_index,60)),
            asyncio.create_task(worker("control",control_poll,1))])
        if sliced_cleanup:
            tasks.append(asyncio.create_task(worker("scratch_cleanup",clean_scratch,5)))
        if profiler.enabled:
            tasks.append(asyncio.create_task(worker("performance_report",performance_report,60)))
        stop.ready=True
        await drain_workers(stop,tasks,scanner_task,receipt_writer,supervisor.pause,log)
    finally:
        for task in tasks: task.cancel()
        if tasks: await asyncio.gather(*tasks,return_exceptions=True)
        for c in reversed(clients):
            try: await asyncio.wait_for(c.disconnect(),2 if stop.requested else 30)
            except Exception: pass

async def run_service(db,data,owner):
    stop=Shutdown()
    with stop.signals():
        try:
            delay=cooldown(db)
            if delay:
                log(state="cooldown",seconds=round(delay))
                await stop.sleep(delay)
            if not stop.requested:
                if os.getenv("EDZ_CLEANUP_SLICE_V19","false").lower()=="true":
                    from .cleanup_indexes_v19 import install
                    log(stage="cleanup_indexes_v19",**install(db,data,reserve_bytes=RESERVE))
                await supervise_startup(stop,run(db,data,owner,stop))
        except Exception as exc:
            record_flood(db,exc)
            log(state="stopped",error=diagnostic_reason(exc),frames=[
                {"file":Path(f.filename).name,"line":f.lineno,"function":f.name}
                for f in traceback.extract_tb(exc.__traceback__)[-6:]])
            await stop.sleep(max(30,min(3600,cooldown(db))))
            raise SystemExit(1) from None

def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("telethon").setLevel(logging.ERROR)
    data,_,_=configuration(1)
    with InstanceLock(data/"edzbot.lock"),InstanceLock(data/"runtime.lock") as owner:
        db=StateV2(data/"state-v2.sqlite3")
        try: asyncio.run(run_service(db,data,owner))
        except KeyboardInterrupt: pass
        finally: db.close()

if __name__=="__main__":
    main()
