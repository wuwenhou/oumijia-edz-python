"""One-time explicit Part updates. Preserve all previous Telegram receipts.

Uses the ordinary publisher's validated adapter, account slot and local
validation. An ambiguous request cannot be claimed again.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path

from .publisher_v2 import Publisher, RemoteReceipt, PublishHeld, commit_upload_receipt, NoSendRetry, record_no_send_retry
from .state_v2 import StateError
from .filename_inventory_v2 import record_name


class UpdatePublisher:
    def __init__(self,publisher: Publisher):
        self.p=publisher
        self.db=publisher.db

    def claim(self):
        with self.db.tx():
            if not self.p._ready() or self.p._cooldown():
                return None
            slot=self.p.slot
            if self.db.conn.execute("SELECT 1 FROM publish_attempts WHERE slot=? AND stage IN ('preparing','sending')",(slot,)).fetchone():
                return None
            if self.db.conn.execute("SELECT 1 FROM update_requests WHERE slot=? AND state IN ('preparing','sending')",(slot,)).fetchone():
                return None
            row=self.db.conn.execute("""SELECT u.id FROM update_requests u
                JOIN outputs o ON o.id=u.output_id JOIN output_validation v ON v.output_id=o.id
                WHERE u.state='authorized' AND u.sha256=o.sha256 AND v.sha256=o.sha256
                AND v.generated=0 AND o.part_key=u.part_key AND o.chat_id=u.chat_id AND o.message_id=u.message_id
                AND EXISTS(SELECT 1 FROM receipts r WHERE r.destination_id=? AND r.part_key=u.part_key)
                AND NOT EXISTS(SELECT 1 FROM publish p WHERE p.part_key=u.part_key AND p.state<>'posted')
                ORDER BY u.id LIMIT 1""",(self.p.dest,)).fetchone()
            if row is None:
                return None
            token=uuid.uuid4().hex
            self.db.conn.execute("UPDATE update_requests SET state='preparing',slot=?,token=? WHERE id=?",(slot,token,row[0]))
            return token

    def _get(self,token):
        r=self.db.conn.execute("""SELECT u.*,o.path,o.sha256 AS output_sha FROM update_requests u
            JOIN outputs o ON o.id=u.output_id WHERE u.token=? AND u.slot=?""",(token,self.p.slot)).fetchone()
        if r is None or r["sha256"]!=r["output_sha"]:
            raise StateError("Unknown or changed update claim")
        return dict(r)

    def _hold(self,token,exc,sending):
        with self.db.tx():
            row=self._get(token)
            if row["state"] in ("preparing","sending","ambiguous"):
                self.db.conn.execute("UPDATE update_requests SET state=?,reason=? WHERE token=?",
                    ("ambiguous" if sending else "held",type(exc).__name__,token))
            seconds=getattr(exc,"seconds",None)
            if type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError","SlowModeWaitError","SlowModeWait") and isinstance(seconds,(int,float)):
                self.db.conn.execute("""INSERT INTO scanner_control VALUES('flood_until',?)
                    ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)""",(self.p.clock()+max(1,seconds),))

    def _candidate(self,token,mid,state):
        if not isinstance(mid,int) or mid<=0:
            raise PublishHeld("No positive acknowledgement")
        with self.db.tx():
            row=self._get(token)
            if row["state"]!=state or (row["candidate_message_id"] is not None and row["candidate_message_id"]!=mid):
                raise StateError("Conflicting update acknowledgement")
            self.db.conn.execute("UPDATE update_requests SET candidate_message_id=? WHERE token=?",(mid,token))

    def _confirm(self,token,receipt,size):
        with self.db.tx():
            row=self._get(token)
            if (row["state"] not in ("sending","ambiguous") or not isinstance(receipt,RemoteReceipt)
                or receipt.destination_id!=self.p.dest or receipt.message_id!=row["candidate_message_id"]
                or receipt.part_key!=row["part_key"] or receipt.sha256!=row["sha256"] or receipt.size_bytes!=size):
                raise PublishHeld("Update receipt mismatch")
            commit_upload_receipt(self.db,self.p.dest,row,receipt,token,filename_only=self.p.filename_only)
            self.db.conn.execute("UPDATE update_requests SET state='posted',reason=NULL WHERE token=?",(token,))

    async def execute(self,token):
        row=self._get(token)
        if row["state"]!="preparing":
            raise StateError("Update is not an unused claim")
        sending=False
        try:
            path,size=await asyncio.to_thread(self.p._local,row)
            with self.db.tx():
                if self._get(token)["state"]!="preparing":
                    raise StateError("Stale update claim")
                if not self.p._ready() or self.p._cooldown():
                    self.db.conn.execute("UPDATE update_requests SET state='authorized',token=NULL,slot=NULL WHERE token=?",(token,))
                    return "paused"
                self.db.conn.execute("UPDATE update_requests SET state='sending' WHERE token=?",(token,))
            sending=True
            mid=await asyncio.wait_for(self.p.adapter.send(self.p.dest,path,token),self.p.timeout)
            self._candidate(token,mid,"sending")
            receipt=await asyncio.wait_for(self.p.adapter.verify(self.p.dest,mid),self.p.timeout)
            self._confirm(token,receipt,size)
            return "posted"
        except asyncio.CancelledError:
            raise
        except NoSendRetry as exc:
            with self.db.tx():
                current=self._get(token)
                if current["state"]!="sending" or current["candidate_message_id"] is not None:
                    raise StateError("Unexpected unsent update retry state")
                record_no_send_retry(self.db,exc,self.p.clock)
                self.db.conn.execute("UPDATE update_requests SET state='authorized',token=NULL,slot=NULL,reason=NULL WHERE token=?",(token,))
            return "deferred_before_send"
        except Exception as exc:
            self._hold(token,exc,sending)
            return "ambiguous" if sending else "held"

    async def reconcile(self,token):
        row=self._get(token)
        if row["state"]!="ambiguous":
            raise StateError("Update is not ambiguous")
        if self.p._cooldown():
            return "ambiguous"
        try:
            _,size=await asyncio.to_thread(self.p._local,row)
            mid=row["candidate_message_id"]
            if mid is None:
                mid=await asyncio.wait_for(self.p.adapter.find(self.p.dest,token),self.p.timeout)
                if mid is None:
                    return "ambiguous"
                self._candidate(token,mid,"ambiguous")
            receipt=await asyncio.wait_for(self.p.adapter.verify(self.p.dest,mid),self.p.timeout)
            self._confirm(token,receipt,size)
            return "posted"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._hold(token,exc,True)
            return "ambiguous"

    async def run_once(self):
        token=self.claim()
        return None if token is None else await self.execute(token)
