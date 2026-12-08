"""Phase 6: four durable publisher slots, positive remote receipts only.

Adapter contract (authenticated and identity-checked by the future supervisor):
 send(destination_id, path, request_token) -> positive message ID
 verify(destination_id, message_id) -> RemoteReceipt (downloaded bytes + manifest)
 find(destination_id, request_token) -> candidate message ID or None
An absent search result NEVER proves a send failed. Adapter must not retry a
non-idempotent send. All API limits must be honored. This module never deletes.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .archive import sha256_file
from .prepared_v4 import Prepared, identity, source_media
from .destination_inventory import verified_manifest_keys
from .state_v2 import StateError, StateV2
from .filename_inventory_v2 import file_key, is_file_key, name_ready, record_name, publication_name_key


@dataclass(frozen=True)
class RemoteReceipt:
    destination_id: int
    message_id: int
    part_key: str
    sha256: str
    size_bytes: int
    filename: str | None = None
    request_token: str | None = None


class PublishHeld(StateError):
    pass


class ProofSliceYield(Exception):
    """Positive partial proof durably saved; not an error or receipt."""


class NoSendRetry(StateError):
    """Transport proved the channel-post RPC was never invoked."""
    def __init__(self, cause):
        self.cause=cause
        super().__init__(type(cause).__name__)


def record_no_send_retry(db, exc, clock=time.time):
    # Called in the same transaction as releasing the unsent claim.
    seconds=getattr(exc.cause,"seconds",None)
    if type(exc.cause).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError","SlowModeWaitError","SlowModeWait") and isinstance(seconds,(int,float)):
        db.conn.execute("""INSERT INTO scanner_control VALUES('flood_until',?)
            ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)""",(clock()+max(1,seconds),))


def publication_in_flight(db):
    """Only live preparations or sends fence a metadata catch-up.
    Durable uncertain/held names remain excluded by the claim query.
    """
    return bool(db.conn.execute("SELECT 1 FROM publish_attempts WHERE stage IN ('preparing','sending')").fetchone()
        or db.conn.execute("SELECT 1 FROM update_requests WHERE state IN ('preparing','sending')").fetchone())


def commit_upload_receipt(db, destination, row, receipt, token, *, filename_only=False):
    """Called inside the confirmation transaction after byte/size checks.
    A metadata catch-up may have indexed an ambiguous upload's filename.
    Promote only matching inventory evidence, never replace another upload.
    """
    key=row["part_key"]
    existing=db.conn.execute("SELECT part_key,origin FROM receipts WHERE destination_id=? AND message_id=?",
        (destination,receipt.message_id)).fetchall()
    if filename_only:
        if (receipt.filename is None or file_key(receipt.filename)!=publication_name_key(key,row["path"])
            or receipt.request_token!=token):
            raise PublishHeld("Remote filename or request token mismatch")
        expected={key,file_key(receipt.filename)}
        if any(r["origin"]!="inventory" or r["part_key"] not in expected for r in existing):
            raise PublishHeld("Conflicting existing remote receipt")
        if db.conn.execute("SELECT 1 FROM upload_proofs WHERE destination_id=? AND message_id=?",
            (destination,receipt.message_id)).fetchone():
            raise PublishHeld("Remote message already confirmed")
    elif existing:
        raise PublishHeld("Remote message already has a receipt")
    db.conn.execute("""INSERT INTO receipts VALUES(?,?,?,'upload')
        ON CONFLICT(destination_id,message_id,part_key) DO UPDATE SET origin='upload'""",
        (destination,receipt.message_id,key))
    db.conn.execute("INSERT INTO upload_proofs VALUES(?,?,?,?,?)",
        (destination,receipt.message_id,key,receipt.sha256,receipt.size_bytes))
    if receipt.filename is not None:
        record_name(db,destination,receipt.message_id,receipt.filename)


def bind_publisher(db: StateV2, slot: int, account_id: int):
    if type(slot) is not int or slot not in (1,2,3,4) or not isinstance(account_id,int) or account_id<=0:
        raise ValueError("Invalid publisher identity")
    with db.tx():
        old=db.conn.execute("SELECT account_id FROM publisher_accounts WHERE slot=?",(slot,)).fetchone()
        if old and old[0]!=account_id:
            raise StateError("Publisher identity change requires explicit migration")
        other=db.conn.execute("SELECT slot FROM publisher_accounts WHERE account_id=?",(account_id,)).fetchone()
        if other and other[0]!=slot:
            raise StateError("Publisher slots cannot use the same account")
        db.conn.execute("INSERT OR IGNORE INTO publisher_accounts VALUES(?,?)",(slot,account_id))


def approve_generated(db: StateV2, output_id: int, sha: str, evidence: str):
    """Trusted operator only: evidence must reference actual EPLAN import validation."""
    if not evidence.strip():
        raise ValueError("Validation evidence required")
    with db.tx():
        n=db.conn.execute("""UPDATE output_validation SET approval=?
            WHERE output_id=? AND sha256=? AND generated=1
            AND EXISTS(SELECT 1 FROM outputs o WHERE o.id=output_validation.output_id AND o.sha256=?)""",
            (evidence,output_id,sha,sha)).rowcount
        if n!=1:
            raise StateError("Generated output or hash not found")


def _inventory_ready(db, dest):
    return db.conn.execute("""SELECT 1 FROM destination d JOIN inventory_progress i ON i.chat_id=d.chat_id
        WHERE d.chat_id=? AND d.complete=1 AND i.exhausted=1
        AND i.cursor=d.highwater AND i.snapshot=d.highwater
        AND NOT EXISTS(SELECT 1 FROM inventory_unresolved u WHERE u.destination_id=d.chat_id)""",(dest,)).fetchone() is not None


def set_publish_enabled(db: StateV2, dest: int, enabled: bool):
    """Explicit operator interlock. Not a production startup command."""
    with db.tx():
        if enabled and (not (_inventory_ready(db,dest) or name_ready(db,dest)) or
                       db.conn.execute("SELECT count(*) FROM publisher_accounts").fetchone()[0]!=4):
            raise StateError("Inventory or account gate closed")
        db.conn.execute("UPDATE publish_policy SET enabled=? WHERE id=1",(int(enabled),))


class Publisher:
    def __init__(self, db: StateV2, adapter, *, slot: int, account_id: int,
                 destination_id: int, roots, max_upload_bytes: int,
                 manifest_reader=verified_manifest_keys, clock=time.time, timeout=3600, structural_auto=False, preserve_archive=False, filename_only=False, ack_queue=None, ack_commit=False):
        if max_upload_bytes<=0 or timeout<=0:
            raise ValueError("Explicit positive upload size limit and timeout required")
        self.db,self.adapter=db,adapter
        self.slot,self.account_id,self.dest=slot,account_id,destination_id
        self.roots=tuple(Path(p).resolve(strict=True) for p in roots)
        if not self.roots:
            raise ValueError("No permitted artifact roots")
        self.limit,self.reader,self.clock,self.timeout=max_upload_bytes,manifest_reader,clock,timeout
        self.structural_auto=bool(structural_auto)
        self.preserve_archive=bool(preserve_archive)
        self.filename_only=bool(filename_only)
        self.ack_queue=ack_queue
        self.ack_commit=bool(ack_commit)
        self.on_ack=None
        if self.ack_commit and (not self.filename_only or ack_queue is None or not callable(getattr(adapter,'send_ack_prepared',None))):
            raise ValueError('RC24 ACK requires prepared transport and filename-only reservation queue')
        bind_publisher(db,slot,account_id)

    def _ready(self, *, original=False):
        return (not self.db.conn.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()[0] and
                (name_ready(self.db,self.dest) if original or self.filename_only else _inventory_ready(self.db,self.dest)) and
                bool(self.db.conn.execute("SELECT enabled FROM publish_policy WHERE id=1").fetchone()[0]))

    def _cooldown(self):
        row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
        return row is not None and row[0]>self.clock()

    def claim(self):
        with self.db.tx():
            if self.ack_queue is not None and not self.ack_queue.can_claim():
                return None
            part_ready=self._ready()
            raw_ready=self.preserve_archive and self._ready(original=True)
            if not (part_ready or raw_ready) or self._cooldown():
                return None
            if self.db.conn.execute("SELECT 1 FROM publish_attempts WHERE slot=? AND stage IN ('preparing','sending')",(self.slot,)).fetchone():
                return None
            if self.db.conn.execute("SELECT 1 FROM update_requests WHERE slot=? AND state IN ('preparing','sending')",(self.slot,)).fetchone():
                return None
            owned=self.ack_queue is not None and getattr(self.ack_queue,"dispatcher",False)
            rows=self.candidates(part_ready,raw_ready,assignment="owned" if owned else None,limit=1)
            row=rows[0] if rows else None
            if row is None:
                return None
            token=uuid.uuid4().hex
            self.db.conn.execute("INSERT INTO publish VALUES(?,?,?,'claimed',?,?)",(row["part_key"],self.dest,row["id"],token,self.clock()))
            self.db.conn.execute("INSERT INTO publish_attempts(token,slot,stage,started_at) VALUES(?,?,'preparing',?)",(token,self.slot,self.clock()))
            if owned:
                self.db.conn.execute("DELETE FROM publisher_v10_dispatch WHERE output_id=? AND slot=?",(row["id"],self.slot))
            return dict(row,token=token)

    def candidates(self,part_ready,raw_ready,*,assignment=None,limit=1):
        query="""SELECT o.*,f.size_bytes AS source_bytes FROM outputs o JOIN output_validation v ON v.output_id=o.id
            JOIN source_files f ON f.chat_id=o.chat_id AND f.message_id=o.message_id
            WHERE v.sha256=o.sha256 AND (v.generated=0 OR v.approval IS NOT NULL OR ?=1)
            AND ((?=1 AND o.part_key LIKE '@edz-file:%') OR
                 (?=1 AND o.part_key NOT LIKE '@edz-file:%' AND (?=0 OR f.kind='edz')))
            AND NOT EXISTS(SELECT 1 FROM update_requests u WHERE u.chat_id=o.chat_id AND u.message_id=o.message_id)
            AND NOT EXISTS(SELECT 1 FROM publish p WHERE p.part_key=o.part_key)
            AND (?=1 OR NOT EXISTS(SELECT 1 FROM receipts r WHERE r.destination_id=? AND r.part_key=o.part_key))
            AND (?=0 OR (
                NOT EXISTS(SELECT 1 FROM receipts r WHERE r.destination_id=? AND r.part_key=edz_name_key(o.part_key,o.path))
                AND NOT EXISTS(SELECT 1 FROM publish p JOIN outputs x ON x.id=p.output_id
                  WHERE p.destination_id=? AND edz_name_key(x.part_key,x.path)=edz_name_key(o.part_key,o.path))
                AND NOT EXISTS(SELECT 1 FROM update_requests u JOIN outputs x ON x.id=u.output_id
                  WHERE u.state<>'posted' AND edz_name_key(x.part_key,x.path)=edz_name_key(o.part_key,o.path))
            ))
            ORDER BY o.id LIMIT ?"""
        if self.ack_queue is not None:
            query=query.replace("FROM outputs o JOIN output_validation","FROM outputs o JOIN publisher_v4_names n ON n.output_id=o.id JOIN output_validation")
            query=query.replace("publish p JOIN outputs x ON x.id=p.output_id","publish p JOIN publisher_v4_names x ON x.output_id=p.output_id")
            query=query.replace("update_requests u JOIN outputs x ON x.id=u.output_id","update_requests u JOIN publisher_v4_names x ON x.output_id=u.output_id")
            query=query.replace("edz_name_key(o.part_key,o.path)","n.name_key").replace("edz_name_key(x.part_key,x.path)","x.name_key")

        args=(int(self.structural_auto),int(raw_ready),int(part_ready),int(self.preserve_archive),
              int(self.filename_only),self.dest,int(self.filename_only),self.dest,self.dest)
        if assignment=="owned":
            query=query.replace("WHERE v.sha256", "JOIN publisher_v10_dispatch d ON d.output_id=o.id AND d.name_key=n.name_key AND d.part_key=o.part_key WHERE d.slot=? AND v.sha256")
            args=(self.slot,)+args
        elif assignment=="unassigned":
            query=query.replace("ORDER BY o.id LIMIT ?", """AND NOT EXISTS(SELECT 1 FROM publisher_v10_dispatch d
                WHERE d.output_id=o.id OR d.part_key=o.part_key OR d.name_key=n.name_key)
                ORDER BY o.id LIMIT ?""")
        return self.db.conn.execute(query,(*args,limit)).fetchall()

    def _get(self, token):
        row=self.db.conn.execute("""SELECT p.*,a.slot,a.stage,a.candidate_message_id,o.path,o.sha256
            FROM publish p JOIN publish_attempts a USING(token) JOIN outputs o ON o.id=p.output_id
            WHERE p.token=? AND p.destination_id=? AND a.slot=?""",(token,self.dest,self.slot)).fetchone()
        if row is None:
            raise StateError("Unknown or foreign publisher claim")
        return dict(row)

    def _local(self,row):
        raw=Path(row["path"])
        if raw.is_symlink() or not raw.is_file():
            raise PublishHeld("Artifact unavailable or symlink")
        path=raw.resolve(strict=True)
        if not any(path.is_relative_to(root) for root in self.roots):
            raise PublishHeld("Artifact outside permitted roots")
        size=path.stat().st_size
        if not 0<size<=self.limit:
            raise PublishHeld("Artifact exceeds account upload limit")
        actual=(file_key(path.name),) if is_file_key(row["part_key"]) else tuple(self.reader(path))
        if sha256_file(path)!=row["sha256"] or actual!=(row["part_key"],):
            raise PublishHeld("Artifact hash or Part changed")
        return path,size

    def _prepare(self,row):
        path=Path(row["path"]).resolve(strict=True)
        before=identity(path)
        checked,size=self._local(row)
        if checked!=path or identity(path)!=before or size!=before[2]:
            raise PublishHeld("Artifact changed during preparation")
        return Prepared(path,row["part_key"],row["sha256"],before)

    def _hold(self, token, exc, stage, *, proof=False):
        with self.db.tx():
            row=self._get(token)
            if row["stage"]=="posted":
                return
            expected=("preparing",) if stage=="held" else ("sending","ambiguous")
            if row["stage"] not in expected:
                return
            self.db.conn.execute("UPDATE publish SET state='ambiguous',updated_at=? WHERE token=?",(self.clock(),token))
            reason=type(exc).__name__
            if isinstance(exc,PublishHeld):
                reason+=": "+str(exc)[:160]
            self.db.conn.execute("UPDATE publish_attempts SET stage=?,reason=? WHERE token=?",(stage,reason,token))
            seconds=getattr(exc,"seconds",None)
            if type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError","SlowModeWaitError","SlowModeWait") and isinstance(seconds,(int,float)):
                deadline=self.clock()+max(1,seconds)
                self.db.conn.execute("""INSERT INTO scanner_control VALUES('flood_until',?)
                    ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)""",(deadline,))
                if proof and self.ack_queue is not None:
                    self.ack_queue.note_proof_flood(deadline)

    def _confirm(self, token, receipt, size):
        with self.db.tx():
            self._confirm_tx(token,receipt,size)

    def _confirm_tx(self, token, receipt, size):
        if not self.db.conn.in_transaction:
            raise StateError("Confirmation requires transaction")
        row=self._get(token)
        if (not isinstance(receipt,RemoteReceipt) or receipt.destination_id!=self.dest
            or not isinstance(receipt.message_id,int) or receipt.message_id<=0
            or receipt.message_id!=row["candidate_message_id"]
            or receipt.part_key!=row["part_key"] or receipt.sha256!=row["sha256"]
            or receipt.size_bytes!=size):
            raise PublishHeld("Remote receipt does not match artifact")
        if row["stage"] not in ("sending","ambiguous"):
            raise StateError("Invalid receipt stage")
        commit_upload_receipt(self.db,self.dest,row,receipt,token,filename_only=self.filename_only)
        self.db.conn.execute("UPDATE publish SET state='posted',updated_at=? WHERE token=?",(self.clock(),token))
        self.db.conn.execute("UPDATE publish_attempts SET stage='posted',reason=NULL WHERE token=?",(token,))
        if self.ack_queue is not None:
            self.ack_queue.finish(token)

    async def execute(self, claim):
        token=claim["token"]
        row=self._get(token)
        if row["stage"]!="preparing":
            raise StateError("Claim is not ready for first send")
        sending=False
        try:
            prepared=None
            if self.ack_queue is not None and callable(getattr(self.adapter,"send_prepared",None)):
                async with self.ack_queue.preparation:
                    prepared=await asyncio.to_thread(self._prepare,row)
                path,size=prepared.path,prepared.size
                if getattr(self.adapter,"fast_path",False):
                    from dataclasses import replace
                    prepared=replace(prepared,source=source_media(self.db,row,path,size))
            else:
                path,size=await asyncio.to_thread(self._local,row)
            with self.db.tx():
                if self._get(token)["stage"]!="preparing":
                    raise StateError("Stale claim")
                if (not self._ready(original=is_file_key(row["part_key"])) or self._cooldown()
                    or (self.filename_only and self.db.conn.execute("SELECT 1 FROM receipts WHERE destination_id=? AND part_key=?",
                        (self.dest,publication_name_key(row["part_key"],row["path"]))).fetchone())):
                    # No network call occurred: release this unsent claim atomically.
                    self.db.conn.execute("DELETE FROM publish_attempts WHERE token=?",(token,))
                    self.db.conn.execute("DELETE FROM publish WHERE token=?",(token,))
                    return "paused"
                if self.ack_queue is not None and not self.ack_queue.reserve(token,size):
                    self.db.conn.execute("DELETE FROM publish_attempts WHERE token=?",(token,))
                    self.db.conn.execute("DELETE FROM publish WHERE token=?",(token,))
                    return "backpressure"
                self.db.conn.execute("UPDATE publish_attempts SET stage='sending' WHERE token=?",(token,))
            sending=True
            if self.ack_commit:
                if prepared is None:
                    raise StateError("ACK mode requires prepared artifact")
                operation=self.adapter.send_ack_prepared(self.dest,prepared,token)
            elif prepared is not None:
                operation=self.adapter.send_prepared(self.dest,prepared,token)
            else:
                sender=self.adapter.send_original if is_file_key(row["part_key"]) else self.adapter.send
                operation=sender(self.dest,path,token)
            if self.ack_commit:
                # Construct only the chosen coroutine; legacy send is never invoked.
                from .ack_commit_v24 import commit_ack
                ack=await asyncio.wait_for(operation,self.timeout)
                with self.db.tx():
                    commit_ack(self,token,prepared,ack)
                self.ack_queue.wake.set()
                if self.on_ack is not None:
                    self.on_ack(self.slot,str(prepared.path))
                return "posted_ack"
            mid=await asyncio.wait_for(operation,self.timeout)
            if not isinstance(mid,int) or mid<=0:
                raise PublishHeld("No positive upload acknowledgement")
            with self.db.tx():
                if self._get(token)["stage"]!="sending":
                    raise StateError("Send claim changed")
                self.db.conn.execute("UPDATE publish_attempts SET candidate_message_id=? WHERE token=?",(mid,token))
                if self.ack_queue is not None:
                    # V2-compatible conservative unconfirmed state. The explicit
                    # durable queue distinguishes ACK_PENDING_VERIFY from unknown sends.
                    self.ack_queue.ack(token,self.clock())
            if self.ack_queue is not None:
                return "awaiting_verification"
            receipt=await asyncio.wait_for(self.adapter.verify(self.dest,mid),self.timeout)
            self._confirm(token,receipt,size)
            return "posted"
        except asyncio.CancelledError:
            # Exclusive recovery makes any interrupted claim ambiguous.
            raise
        except NoSendRetry as exc:
            # Only transport evidence from before the channel-post RPC is
            # retryable. Never release an attempt with a candidate ID.
            with self.db.tx():
                current=self._get(token)
                if current["stage"]!="sending" or current["candidate_message_id"] is not None:
                    raise StateError("Unexpected unsent retry state")
                record_no_send_retry(self.db,exc,self.clock)
                self.db.conn.execute("DELETE FROM publish_attempts WHERE token=?",(token,))
                self.db.conn.execute("DELETE FROM publish WHERE token=?",(token,))
            return "deferred_before_send"
        except Exception as exc:
            self._hold(token,exc,"ambiguous" if sending else "held")
            return "ambiguous" if sending else "held"

    async def reconcile(self,token,*,receipt_sink=None,slice_proof=False):
        """No send call, no negative-evidence retries, even when search is empty."""
        row=self._get(token)
        if row["stage"]!="ambiguous":
            raise StateError("Only ambiguous attempts can be reconciled")
        if self._cooldown() or (self.ack_queue is not None and self.ack_queue.proof_delay()):
            return "ambiguous"
        try:
            path,size=await asyncio.to_thread(self._local,row)
            mid=row["candidate_message_id"]
            if mid is None:
                mid=await asyncio.wait_for(self.adapter.find(self.dest,token),self.timeout)
                if not isinstance(mid,int) or mid<=0:
                    self._hold(token,PublishHeld("No matching remote request found"),"ambiguous")
                    return "ambiguous"
                with self.db.tx():
                    if self._get(token)["stage"]!="ambiguous":
                        raise StateError("Claim changed during reconciliation")
                    current=self._get(token)["candidate_message_id"]
                    if current is not None and current!=mid:
                        raise StateError("Conflicting reconciliation candidates")
                    self.db.conn.execute("UPDATE publish_attempts SET candidate_message_id=? WHERE token=?",(mid,token))
            verify_local=getattr(self.adapter,"verify_local",None)
            if slice_proof and size>10*1024*1024:
                verify_local=getattr(self.adapter,"verify_local_slice",verify_local)
            operation=(verify_local(self.dest,mid,path,row["sha256"],size,token)
                       if verify_local is not None else self.adapter.verify(self.dest,mid))
            receipt=await asyncio.wait_for(operation,self.timeout)
            if receipt_sink is not None:
                await receipt_sink(self,token,receipt,size)
                return "buffered"
            self._confirm(token,receipt,size)
            return "posted"
        except ProofSliceYield:
            # No receipt, no error, no failure counter, no deletion.
            return "proof_yield"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._hold(token,exc,"ambiguous",proof=True)
            return "ambiguous"

    async def run_once(self):
        claim=self.claim()
        return None if claim is None else await self.execute(claim)
