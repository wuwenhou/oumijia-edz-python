"""Persistent destination pacing. Never erase or shorten Telegram cooldowns."""
from __future__ import annotations
import asyncio
import math
import time

class RatePolicy:
    def __init__(self,db,*,default=12,minimum=12,clock=time.time,slot_gap=None):
        self.db,self.clock=db,clock
        self.slot_gap=slot_gap
        self.default,self.minimum=float(default),float(minimum)
        if not (math.isfinite(self.default) and math.isfinite(self.minimum) and 1.2<=self.minimum<=self.default<=3600):
            raise ValueError("Approved pacing range: 1.2 <= minimum <= default <= 3600")
        with db.tx():
            for k,v in (("v4_interval",self.default),("v4_target",self.default),("v4_auto",0),("v4_seen_flood",0),("v4_clean_since",clock())):
                db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES(?,?)",(k,v))
            # A restart with stricter configuration must not retain a faster interval.
            for k in ("v4_interval","v4_target"):
                self._set(k,self._bound(self._get(k)))
            # Max mode is opt-in via authenticated /limit max, not restart.
            self.db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES('v8_max_mode',0)")
            self.db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES('v8_last_flood_at',0)")
            # Repair legacy RC4 runaway local interval once. Preserve both
            # next_send and flood_until, and any explicit slower target.
            if not self._get("v5_rate_initialized"):
                self._set("v4_interval",min(self.interval,self._backoff_cap()))
                self._set("v5_rate_initialized",1)
    def _get(self,k):
        r=self.db.conn.execute("SELECT value FROM scanner_control WHERE key=?",(k,)).fetchone()
        return float(r[0]) if r else 0.0
    def _set(self,k,v):
        self.db.conn.execute("INSERT INTO scanner_control VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(k,v))
    def _bound(self,v):
        if not math.isfinite(v): return self.default
        return min(3600,max(self.minimum,v))
    def _backoff_cap(self):
        return min(3600,max(60,self.default,self._bound(self._get("v4_target"))))
    @property
    def interval(self): return self._bound(self._get("v4_interval"))
    def status(self):
        slot_text=f"; nghỉ riêng mỗi bot: {self.slot_gap.interval:g}s" if self.slot_gap is not None else ""
        return f"Khoảng gửi chung: {self.interval:g}s; tối thiểu đã cấu hình: {self.minimum:g}s; AUTO={'MAX' if self._get('v8_max_mode') else ('ON' if self._get('v4_auto') else 'OFF')}; target={self._bound(self._get('v4_target')):g}s; cooldown={max(0,int(self._get('flood_until')-self.clock()))}s; chờ thử xác minh={max(0,int(self._get('v5_proof_until')-self.clock()))}s{slot_text}"
    def command(self,args):
        if not args: return self.status()
        if len(args)!=1: raise ValueError("Dùng /limit [số giây|auto|max|reset]")
        arg=args[0].lower()
        with self.db.tx():
            if arg=="max":
                self._set("v8_max_mode",1)
                self._set("v4_auto",1)
                self._set("v4_target",self.minimum)
                self._set("v4_clean_since",max(self.clock(),self._get("flood_until")))
            elif arg=="auto":
                self._set("v8_max_mode",0)
                self._set("v4_auto",1)
                self._set("v4_clean_since",self.clock())
            elif arg=="reset":
                self._set("v8_max_mode",0)
                self._set("v4_auto",0);self._set("v4_target",self.default);self._set("v4_interval",self.default)
            else:
                value=float(arg)
                if not math.isfinite(value) or not self.minimum<=value<=3600:
                    raise ValueError("Khoảng gửi nằm ngoài giới hạn đã cấu hình")
                self._set("v8_max_mode",0)
                self._set("v4_auto",0);self._set("v4_target",value);self._set("v4_interval",value)
            # Preserve any outstanding deadline; increasing interval also extends
            # the gate conservatively from now. Never clear flood_until.
            self._set("next_send",max(self._get("next_send"),self.clock()+self.interval))
        return self.status()
    def tick(self,queue):
        """Bound local send backoff; never shorten a server or existing send deadline.
        Proof errors have their own more conservative retry deadline.
        Recover toward the approved target only after clean verified progress."""
        now=self.clock()
        with self.db.tx():
            flood=self._get("flood_until")
            if flood>self._get("v4_seen_flood"):
                self._set("v4_seen_flood",flood)
                self._set("v8_last_flood_at",max(now,flood))
                self._set("v4_clean_since",max(now,flood))
                proof=self._get("v5_proof_last_flood")>=flood
                read=self._get("v10_read_flood_until")==flood
                if not (proof or read):
                    self._set("v4_interval",min(self._backoff_cap(),self._bound(max(self.interval*1.5,self.default))))
                self._set("next_send",max(self._get("next_send"),flood))
                return "proof_backoff" if proof else "read_backoff" if read else "backoff"
            if (not self._get("v4_auto") or flood>now or self._get("v5_proof_until")>now):
                return None
            since=self._get("v4_clean_since")
            if self._get("v8_max_mode"):
                # A bounded, evidence-driven increase only after actual new
                # sends are fully verified. No probing during any cooldown,
                # backlog pressure, paused publication, or an idle channel.
                if (now-since<600 or now-self._get("v8_last_flood_at")<3600
                    or self.db.conn.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()[0]
                    or not self.db.conn.execute("SELECT enabled FROM publish_policy WHERE id=1").fetchone()[0]):
                    return None
                n,b=queue._usage()
                if n*4>=queue.max_files or b*4>=queue.max_bytes:
                    return None
                confirmed=self.db.conn.execute("""SELECT count(*) FROM publisher_v4_confirmed
                    WHERE ack_at>=? AND verified_at>=?""",(since,since)).fetchone()[0]
                if confirmed<20:
                    return None
                target=self._bound(self._get("v4_target"))
                if self.interval>target:
                    self._set("v4_interval",max(target,self.interval*0.8))
                    self._set("v4_clean_since",now)
                    return "max_step"
                return None
            if now-since<3600:
                return None
            n,b=queue._usage()
            if n>=queue.max_files or b>=queue.max_bytes: return None
            # Require new positive proof after the last wait, without a fixed
            # minimum throughput that becomes impossible at a slow interval.
            if not self.db.conn.execute("""SELECT 1 FROM publisher_v4_confirmed
                WHERE verified_at>? AND ack_at IS NOT NULL LIMIT 1""",
                (self._get("v4_clean_since"),)).fetchone():
                return None
            target=self._bound(self._get("v4_target"))
            if self.interval>target:
                self._set("v4_interval",max(target,self.interval/1.25))
                self._set("v4_clean_since",now)
                return "recover"
        return None

def record_read_flood(db,deadline):
    """Called within existing read-worker transaction; never shorten global wait."""
    if not db.conn.in_transaction:
        raise RuntimeError("Read cooldown requires transaction")
    previous=db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
    if previous is None or deadline>previous[0]:
        db.conn.execute("INSERT INTO scanner_control VALUES('v10_read_flood_until',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(deadline,))
    db.conn.execute("INSERT INTO scanner_control VALUES('flood_until',?) ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)",(deadline,))

class SlotGap:
    """Independent minimum quiet period after each slot's work outcome.
    Uses monotonic time, not a remote rate allowance. Shared destination
    pacing and every persisted server deadline remain authoritative.
    Each production slot has exactly one send coroutine.
    """
    def __init__(self,interval=0.5,*,clock=time.monotonic,sleep=asyncio.sleep):
        self.interval=float(interval)
        if not math.isfinite(self.interval) or not 0.5<=self.interval<=3600:
            raise ValueError("Bot gap must be 0.5..3600 seconds")
        self.clock,self.sleep=clock,sleep
        self.next_at={slot:0.0 for slot in range(1,5)}
    async def run(self,slot,operation):
        if slot not in self.next_at:
            raise ValueError("Invalid publisher slot")
        while (remaining:=self.next_at[slot]-self.clock())>0:
            await self.sleep(remaining)
        # The operation rechecks global admission and cooldown after the wait.
        try:
            result=await operation()
        except BaseException:
            self.next_at[slot]=self.clock()+self.interval
            raise
        if result is not None:
            self.next_at[slot]=self.clock()+self.interval
        return result
