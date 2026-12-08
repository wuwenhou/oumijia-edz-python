"""Authorized, replay-safe Telegram control command dispatcher.

Transport must supply verified chat/user/message IDs from Telegram, not from
message text. Resolver may access only already accessible Telegram documents.
No shell, arbitrary URLs, joining channels, or reading source captions.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from .download_manager import MAX_GROUP
from .publisher_v2 import _inventory_ready, set_publish_enabled
from .filename_inventory_v2 import name_ready
from .source_scanner import SourceScanner
from .state_v2 import StateError, StateV2


@dataclass(frozen=True)
class FileLink:
    peer: str | int
    message_id: int


def parse_link(text: str) -> FileLink:
    if len(text)>512:
        raise ValueError("Link too long")
    u=urlsplit(text)
    if u.scheme!="https" or u.netloc!="t.me" or u.query or u.fragment:
        raise ValueError("Only direct HTTPS t.me message links are accepted")
    public=re.fullmatch(r"/([A-Za-z][A-Za-z0-9_]{3,31})/([1-9][0-9]{0,9})",u.path)
    private=re.fullmatch(r"/c/([1-9][0-9]{0,12})/([1-9][0-9]{0,9})",u.path)
    if private:
        return FileLink(int("-100"+private[1]),int(private[2]))
    if public and public[1].casefold() not in {"joinchat","share","proxy","socks","login","boost"}:
        return FileLink(public[1],int(public[2]))
    raise ValueError("Unsupported Telegram link")


class Control:
    def __init__(self,db: StateV2,*,chat_id:int,admins,destination_id:int,
                 resolver,check_source=None,notify_scan=None,resume=None,clock=time.time,rate_policy=None,performance=None):
        self.db,self.chat,self.dest=db,chat_id,destination_id
        self.admins=frozenset(admins)
        if chat_id>=0 or chat_id==destination_id or not self.admins or any(type(x) is not int or x<=0 for x in self.admins):
            raise ValueError("Explicit control chat and user whitelist required")
        self.resolver,self.check_source=resolver,check_source
        self.notify_scan,self.resume,self.clock=notify_scan,resume,clock
        self.lock=asyncio.Lock()
        self.rate_policy,self.performance=rate_policy,performance

    def _authorized(self,chat,sender,mid):
        return (type(chat) is int and chat==self.chat and type(sender) is int
                and sender in self.admins and type(mid) is int and mid>0)

    def _network_gate(self):
        row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
        if row and row[0]>self.clock():
            raise StateError("Telegram cooldown in progress")

    async def _resolve(self,text):
        self._network_gate()
        link=parse_link(text)
        chat,msg=await asyncio.wait_for(self.resolver(link),60)
        if type(chat) is not int or chat>=0 or chat in (self.chat,self.dest):
            raise StateError("Source identity rejected")
        if isinstance(link.peer,int) and chat!=link.peer:
            raise StateError("Link chat mismatch")
        if msg is None or msg.id!=link.message_id:
            raise StateError("Link message mismatch")
        if getattr(msg,"noforwards",False):
            raise StateError("Protected document")
        item=SourceScanner._file(msg)
        if item is None or item[3]>MAX_GROUP:
            raise StateError("Unsupported or oversized document")
        return chat,item

    def _queue(self,chat,item,*,part=None,sender=None):
        mid,name,kind,size=item
        with self.db.tx():
            if self.db.conn.execute("SELECT 1 FROM destination WHERE chat_id=?",(chat,)).fetchone():
                raise StateError("Destination cannot be a source")
            if part is not None:
                if kind!="edz" or not (_inventory_ready(self.db,self.dest) or name_ready(self.db,self.dest)):
                    raise StateError("Updates require a direct EDZ and completed inventory")
                if not self.db.conn.execute("SELECT 1 FROM receipts WHERE destination_id=? AND part_key IN (?,edz_name_key(?,''))",(self.dest,part,part)).fetchone():
                    raise StateError("Part not registered on destination")
                if self.db.conn.execute("SELECT 1 FROM publish WHERE part_key=? AND state<>'posted'",(part,)).fetchone():
                    raise StateError("Unresolved ordinary publication")
            source=self.db.conn.execute("SELECT enabled FROM sources WHERE chat_id=?",(chat,)).fetchone()
            if source is None:
                self.db.conn.execute("INSERT INTO sources(chat_id) VALUES(?)",(chat,))
                self.db.conn.execute("INSERT INTO manual_sources VALUES(?)",(chat,))
            elif not source[0]:
                raise StateError("Source disabled")
            old=self.db.conn.execute("SELECT name,kind,size_bytes FROM source_files WHERE chat_id=? AND message_id=?",(chat,mid)).fetchone()
            if old is not None and tuple(old)!=(name,kind,size):
                raise StateError("Existing source metadata changed")
            self.db.conn.execute("INSERT OR IGNORE INTO source_files VALUES(?,?,?,?,?)",(chat,mid,name,kind,size))
            self.db.conn.execute("INSERT OR IGNORE INTO jobs(chat_id,message_id,stage) VALUES(?,?,'download')",(chat,mid))
            if part is None:
                return "QUEUED"
            # Do not resurrect a source after its local artifacts were cleaned.
            if self.db.conn.execute("""SELECT 1 FROM cleanup_journal c WHERE c.path IN (
                SELECT path FROM jobs WHERE chat_id=? AND message_id=?
                UNION SELECT path FROM outputs WHERE chat_id=? AND message_id=?)""",(chat,mid,chat,mid)).fetchone():
                raise StateError("Source already cleaned or deletion pending; submit a new document")
            if self.db.conn.execute("""SELECT 1 FROM publish p JOIN outputs o ON o.id=p.output_id
                WHERE o.chat_id=? AND o.message_id=? AND p.state<>'posted'""",(chat,mid)).fetchone():
                raise StateError("Source has an unsettled ordinary publication")
            if self.db.conn.execute("SELECT 1 FROM update_requests WHERE part_key=? AND state<>'posted'",(part,)).fetchone():
                raise StateError("Part already has a pending update")
            if self.db.conn.execute("SELECT 1 FROM update_requests WHERE chat_id=? AND message_id=? AND part_key=?",(chat,mid,part)).fetchone():
                raise StateError("This exact update was already requested")
            row=self.db.conn.execute("INSERT INTO update_requests(chat_id,message_id,part_key,requested_by,created_at) VALUES(?,?,?,?,?)",
                                     (chat,mid,part,sender,self.clock()))
            return "UPDATE_REQUESTED "+str(row.lastrowid)+"; confirm after processing with /confirmupdate ID SHA256"

    def _confirm_update(self,uid,sha,sender):
        if not re.fullmatch(r"[0-9a-f]{64}",sha):
            raise ValueError("Exact lowercase SHA-256 required")
        with self.db.tx():
            row=self.db.conn.execute("SELECT * FROM update_requests WHERE id=? AND state='requested' AND requested_by=?",(uid,sender)).fetchone()
            if row is None:
                raise StateError("No unconfirmed request for this administrator")
            output=self.db.conn.execute("""SELECT o.id FROM outputs o JOIN output_validation v ON v.output_id=o.id
                JOIN jobs j ON j.chat_id=o.chat_id AND j.message_id=o.message_id AND j.stage='process'
                JOIN jobs d ON d.chat_id=o.chat_id AND d.message_id=o.message_id AND d.stage='download'
                JOIN download_state ds ON ds.job_id=d.id
                WHERE o.chat_id=? AND o.message_id=? AND o.part_key=? AND o.sha256=? AND v.sha256=o.sha256
                AND v.generated=0 AND j.state='done' AND d.state='done' AND o.path=d.path AND ds.final_sha=o.sha256
                AND NOT EXISTS(SELECT 1 FROM cleanup_journal c WHERE c.path=o.path)""",
                (row["chat_id"],row["message_id"],row["part_key"],sha)).fetchone()
            if output is None:
                raise StateError("Exact original single-Part EDZ not verified")
            self.db.conn.execute("UPDATE update_requests SET output_id=?,sha256=?,state='authorized' WHERE id=?",(output[0],sha,uid))
            return "UPDATE_AUTHORIZED "+str(uid)

    def status(self):
        db=self.db.conn
        paused=db.execute("SELECT paused FROM runtime_control").fetchone()[0]
        enabled=db.execute("SELECT enabled FROM publish_policy").fetchone()[0]
        jobs=" ".join(f"{r[0]}:{r[1]}={r[2]}" for r in db.execute("SELECT stage,state,count(*) FROM jobs GROUP BY stage,state"))
        receipts=db.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=? AND part_key NOT LIKE '@edz-file:%'",(self.dest,)).fetchone()[0]
        filenames=db.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=? AND part_key LIKE '@edz-file:%'",(self.dest,)).fetchone()[0]
        errors=db.execute("SELECT count(*) FROM incidents WHERE resolved=0").fetchone()[0]
        return f"PAUSED={paused} UPLOAD={enabled} PART_INVENTORY={int(_inventory_ready(self.db,self.dest))} NAME_INVENTORY={int(name_ready(self.db,self.dest))}\nPARTS={receipts} FILENAMES={filenames} INCIDENTS={errors}\n{jobs}"

    async def _dispatch(self,text,sender,message_id):
        args=text.strip().split()
        if not args or len(text)>1024:
            raise ValueError("Invalid command")
        cmd=args[0].lower()
        if cmd=="/limit" and self.rate_policy is not None:
            return self.rate_policy.command(args[1:])
        if cmd=="/botdelay" and self.rate_policy is not None:
            gap=getattr(self.rate_policy,"slot_gap",None)
            if not callable(getattr(gap,"command",None)):
                raise ValueError("Bot delay runtime configuration requires RC24 ACK mode")
            return gap.command(args[1:])
        if cmd in ("/speed","/benchmark") and len(args)==1 and self.performance is not None:
            metrics=self.performance()
            return (self.rate_policy.status()+"\n" if self.rate_policy else "")+"\n".join(f"{k}: {v}" for k,v in metrics.items())
        if cmd=="/held" and len(args)==1:
            rows=self.db.conn.execute("""SELECT chat_id,message_id FROM jobs WHERE state='held'
                UNION SELECT j.chat_id,j.message_id FROM process_members m JOIN jobs j ON j.id=m.job_id WHERE m.state='held'
                UNION SELECT o.chat_id,o.message_id FROM publish p JOIN outputs o ON o.id=p.output_id WHERE p.state='ambiguous'
                UNION SELECT chat_id,message_id FROM update_requests WHERE state IN ('held','ambiguous')
                ORDER BY chat_id,message_id LIMIT 30""").fetchall()
            return "\n".join(f"source_{abs(r[0])}_msg_{r[1]} (see HELD export)" for r in rows) or "No held cases"
        if cmd=="/backup" and len(args)==1:
            key=f"manual:{self.chat}:{message_id}"
            with self.db.tx():
                self.db.conn.execute("INSERT OR IGNORE INTO source_backups(request_key,origin,requested_by,requested_at) VALUES(?,'manual',?,?)",
                    (key,sender,self.clock()))
            return "BACKUP_QUEUED; /backupstatus to check result"
        if cmd=="/backupstatus" and len(args)==1:
            rows=self.db.conn.execute("""SELECT origin,state,source_commit,reason FROM source_backups
                ORDER BY requested_at DESC LIMIT 10""").fetchall()
            return "\n".join(f"{r[0]} {r[1]} {r[2] or ''} {r[3] or ''}" for r in rows) or "No source backups"
        if cmd=="/status" and len(args)==1:
            return self.status()
        if cmd=="/sources" and len(args)==1:
            rows=self.db.conn.execute("""SELECT s.chat_id,s.enabled,s.checkpoint,
                EXISTS(SELECT 1 FROM manual_sources m WHERE m.chat_id=s.chat_id)
                FROM sources s ORDER BY s.chat_id LIMIT 50""").fetchall()
            return "\n".join(f"{r[0]} enabled={r[1]} checkpoint={r[2]} manual_only={r[3]}" for r in rows) or "No sources"
        if cmd=="/queue" and len(args)==1:
            rows=self.db.conn.execute("SELECT id,stage,state FROM jobs WHERE state<>'done' ORDER BY id LIMIT 30").fetchall()
            return "\n".join(f"{r[0]} {r[1]} {r[2]}" for r in rows) or "Queue empty"
        if cmd=="/downloads" and len(args)==1:
            rows=self.db.conn.execute("""SELECT j.id,j.state,f.size_bytes,COALESCE(d.durable_bytes,0),d.reason
                FROM jobs j JOIN source_files f USING(chat_id,message_id)
                LEFT JOIN download_state d ON d.job_id=j.id WHERE j.stage='download' AND j.state<>'done'
                ORDER BY CASE j.state WHEN 'active' THEN 0 WHEN 'held' THEN 1 ELSE 2 END,j.id LIMIT 30""").fetchall()
            return "\n".join(f"{r[0]} {r[1]} {r[3]}/{r[2]} bytes {r[4] or ''}" for r in rows) or "No pending downloads"
        if cmd=="/publishers" and len(args)==1:
            rows=self.db.conn.execute("""SELECT a.slot,
                (SELECT count(*) FROM publish_attempts p WHERE p.slot=a.slot AND p.stage IN ('preparing','sending')),
                (SELECT count(*) FROM publish_attempts p WHERE p.slot=a.slot AND p.stage='ambiguous'),
                (SELECT count(*) FROM update_requests u WHERE u.slot=a.slot AND u.state IN ('preparing','sending')),
                (SELECT count(*) FROM update_requests u WHERE u.slot=a.slot AND u.state='ambiguous')
                FROM publisher_accounts a ORDER BY a.slot""").fetchall()
            return "\n".join(f"Publisher {r[0]} active={r[1]+r[3]} ambiguous={r[2]+r[4]}" for r in rows) or "No publisher accounts"
        if cmd=="/errors" and len(args)==1:
            rows=self.db.conn.execute("SELECT id,worker,reason FROM incidents WHERE resolved=0 ORDER BY id DESC LIMIT 20").fetchall()
            return "\n".join(f"{r[0]} {r[1]} {r[2][:120]}" for r in rows) or "No unresolved incidents"
        if cmd=="/updates" and len(args)==1:
            rows=self.db.conn.execute("""SELECT u.id,u.part_key,u.state,o.sha256 FROM update_requests u
                LEFT JOIN outputs o ON o.chat_id=u.chat_id AND o.message_id=u.message_id AND o.part_key=u.part_key
                ORDER BY u.id DESC LIMIT 20""").fetchall()
            return "\n".join(f"{r[0]} {r[1]} {r[2]} SHA256={r[3] or 'pending'}" for r in rows) or "No updates"
        if cmd=="/pause" and len(args)==1:
            with self.db.tx():
                self.db.conn.execute("UPDATE runtime_control SET paused=1 WHERE id=1")
                self.db.conn.execute("INSERT INTO scanner_control VALUES('operator_paused',1) ON CONFLICT(key) DO UPDATE SET value=1")
            return "PAUSED: active work may finish; no new claims"
        if cmd=="/pause_upload" and len(args)==1:
            set_publish_enabled(self.db,self.dest,False)
            with self.db.tx(): self.db.conn.execute("INSERT INTO scanner_control VALUES('operator_upload',0) ON CONFLICT(key) DO UPDATE SET value=0")
            return "UPLOAD_DISABLED"
        if cmd=="/resume_upload" and len(args)==1:
            set_publish_enabled(self.db,self.dest,True)
            with self.db.tx(): self.db.conn.execute("INSERT INTO scanner_control VALUES('operator_upload',1) ON CONFLICT(key) DO UPDATE SET value=1")
            return "UPLOAD_ENABLED"
        if cmd=="/resume" and len(args)==1:
            if self.resume is None:
                raise StateError("Supervisor not connected")
            self.resume()
            with self.db.tx(): self.db.conn.execute("INSERT INTO scanner_control VALUES('operator_paused',0) ON CONFLICT(key) DO UPDATE SET value=0")
            return "RESUMED (upload policy unchanged)"
        if cmd=="/scan" and len(args)==1:
            if self.notify_scan is None:
                raise StateError("Scanner not connected")
            self.notify_scan()
            return "SCAN_REQUESTED"
        if cmd=="/addsource" and len(args)==2:
            chat=int(args[1])
            if chat>=0 or chat in (self.chat,self.dest) or self.check_source is None:
                raise StateError("Invalid source or source validator unavailable")
            self._network_gate()
            if not await asyncio.wait_for(self.check_source(chat),60):
                raise StateError("Source access not verified")
            with self.db.tx():
                self.db.conn.execute("INSERT OR IGNORE INTO sources(chat_id) VALUES(?)",(chat,))
                self.db.conn.execute("UPDATE sources SET enabled=1 WHERE chat_id=?",(chat,))
                self.db.conn.execute("DELETE FROM manual_sources WHERE chat_id=?",(chat,))
            if self.notify_scan:
                self.notify_scan()
            return "SOURCE_ENABLED "+str(chat)
        if cmd=="/disablesource" and len(args)==2:
            chat=int(args[1])
            with self.db.tx():
                if self.db.conn.execute("UPDATE sources SET enabled=0 WHERE chat_id=?",(chat,)).rowcount!=1:
                    raise StateError("Source unknown")
            return "SOURCE_DISABLED "+str(chat)
        if cmd=="/updatefile" and len(args)==3:
            chat,item=await self._resolve(args[1])
            return self._queue(chat,item,part=args[2],sender=sender)
        if cmd=="/confirmupdate" and len(args)==3:
            return self._confirm_update(int(args[1]),args[2],sender)
        if (cmd=="/addfile" and len(args)==2) or (len(args)==1 and args[0].startswith("https://")):
            chat,item=await self._resolve(args[-1])
            return self._queue(chat,item)
        raise ValueError("Unknown or malformed command")

    async def handle(self,chat_id,sender_id,message_id,text):
        if not self._authorized(chat_id,sender_id,message_id):
            return None
        return await self._handle_event(chat_id,sender_id,message_id,text)

    async def handle_callback(self,chat_id,sender_id,update_id,command):
        # Telegram update IDs occupy a separate negative audit namespace.
        # Only explicitly permitted administrative actions may use this path.
        if (not self._authorized(chat_id,sender_id,update_id) or
            command not in ("/pause","/resume","/pause_upload","/resume_upload","/scan","/backup")):
            return None
        return await self._handle_event(chat_id,sender_id,-update_id,command)

    async def _handle_event(self,chat_id,sender_id,message_id,text):
        async with self.lock:
            with self.db.tx():
                old=self.db.conn.execute("SELECT sender_id,state,result FROM control_events WHERE chat_id=? AND message_id=?",(chat_id,message_id)).fetchone()
                if old is not None:
                    if old["sender_id"]!=sender_id:
                        return None
                    return old["result"] or "COMMAND_PENDING_REVIEW"
                self.db.conn.execute("INSERT INTO control_events(chat_id,message_id,sender_id,state) VALUES(?,?,?,'running')",(chat_id,message_id,sender_id))
            try:
                result=(await self._dispatch(text,sender_id,message_id))[:3500]
                state="done"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Do not echo arbitrary exception details or secrets into chat.
                result="REJECTED "+type(exc).__name__
                state="failed"
                seconds=getattr(exc,"seconds",None)
                if type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError") and isinstance(seconds,(int,float)):
                    with self.db.tx():
                        self.db.conn.execute("""INSERT INTO scanner_control VALUES('flood_until',?)
                            ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)""",(self.clock()+max(1,seconds),))
            with self.db.tx():
                self.db.conn.execute("UPDATE control_events SET state=?,result=? WHERE chat_id=? AND message_id=?",(state,result,chat_id,message_id))
            return result
