"""Persistent destination pacing. Never erase or shorten Telegram cooldowns."""
from __future__ import annotations
import math
import time

class RatePolicy:
    def __init__(self,db,*,default=12,minimum=12,clock=time.time):
        self.db,self.clock=db,clock
        self.default,self.minimum=float(default),float(minimum)
        if not (math.isfinite(self.default) and math.isfinite(self.minimum) and 1.2<=self.minimum<=self.default<=3600):
            raise ValueError("Approved pacing range: 1.2 <= minimum <= default <= 3600")
        with db.tx():
            for k,v in (("v4_interval",self.default),("v4_target",self.default),("v4_auto",0),("v4_seen_flood",0),("v4_clean_since",clock())):
                db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES(?,?)",(k,v))
            # A restart with stricter configuration must not retain a faster interval.
            for k in ("v4_interval","v4_target"):
                self._set(k,self._bound(self._get(k)))
    def _get(self,k):
        r=self.db.conn.execute("SELECT value FROM scanner_control WHERE key=?",(k,)).fetchone()
        return float(r[0]) if r else 0.0
    def _set(self,k,v):
        self.db.conn.execute("INSERT INTO scanner_control VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(k,v))
    def _bound(self,v):
        if not math.isfinite(v): return self.default
        return min(3600,max(self.minimum,v))
    @property
    def interval(self): return self._bound(self._get("v4_interval"))
    def status(self):
        return f"Khoảng gửi chung: {self.interval:g}s; tối thiểu đã cấu hình: {self.minimum:g}s; AUTO={'ON' if self._get('v4_auto') else 'OFF'}; cooldown={max(0,int(self._get('flood_until')-self.clock()))}s"
    def command(self,args):
        if not args: return self.status()
        if len(args)!=1: raise ValueError("Dùng /limit [số giây|auto|reset]")
        arg=args[0].lower()
        with self.db.tx():
            if arg=="auto":
                self._set("v4_auto",1)
                self._set("v4_clean_since",self.clock())
            elif arg=="reset":
                self._set("v4_auto",0);self._set("v4_target",self.default);self._set("v4_interval",self.default)
            else:
                value=float(arg)
                if not math.isfinite(value) or not self.minimum<=value<=3600:
                    raise ValueError("Khoảng gửi nằm ngoài giới hạn đã cấu hình")
                self._set("v4_auto",0);self._set("v4_target",value);self._set("v4_interval",value)
            # Preserve any outstanding deadline; increasing interval also extends
            # the gate conservatively from now. Never clear flood_until.
            self._set("next_send",max(self._get("next_send"),self.clock()+self.interval))
        return self.status()
    def tick(self,queue):
        """Back off on new server wait; restore only toward explicit target after 24h.
        No automatic probing below the configured/approved target."""
        now=self.clock()
        with self.db.tx():
            flood=self._get("flood_until")
            if flood>self._get("v4_seen_flood"):
                self._set("v4_seen_flood",flood)
                self._set("v4_clean_since",max(now,flood))
                self._set("v4_interval",self._bound(max(self.interval*1.5,self.default)))
                self._set("next_send",max(self._get("next_send"),flood))
                return "backoff"
            if not self._get("v4_auto") or flood>now or now-self._get("v4_clean_since")<86400:
                return None
            n,b=queue._usage()
            if n>=queue.max_files or b>=queue.max_bytes: return None
            # Require recent confirmed work, not simply a quiet/idle channel.
            stats=queue.stats()
            if stats["v4_verified_last_day"]<100 or stats["v4_verified_last_hour"]<10:
                return None
            target=self._bound(self._get("v4_target"))
            if self.interval>target:
                self._set("v4_interval",max(target,self.interval/1.25))
                self._set("v4_clean_since",now)
                return "recover"
        return None
