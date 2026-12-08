"""Personal publisher gap; zero disables only artificial worker sleep."""
import asyncio
import math
import time
from .rate_v4 import RatePolicy

KEY="v24_bot_gap_seconds"

def parse_gap(value):
    n=float(value)
    if not math.isfinite(n) or not 0<=n<=3600:
        raise ValueError("Bot delay must be a finite number in 0..3600 seconds")
    return n

class PersonalGap:
    def __init__(self,db,default=0.5,*,clock=time.monotonic,sleep=asyncio.sleep):
        self.db,self.clock,self.sleep=db,clock,sleep
        self.last={slot:None for slot in range(1,5)}
        with db.tx():
            db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES(?,?)",(KEY,parse_gap(default)))
        parse_gap(self.interval)
    @property
    def interval(self):
        return parse_gap(self.db.conn.execute("SELECT value FROM scanner_control WHERE key=?",(KEY,)).fetchone()[0])
    def command(self,args):
        if len(args)>1:
            raise ValueError("Dùng /botdelay [giây]")
        if args:
            value=parse_gap(args[0])
            with self.db.tx():
                self.db.conn.execute("UPDATE scanner_control SET value=? WHERE key=?",(value,KEY))
        return f"Nghỉ riêng mỗi bot: {self.interval:g}s (0 = không nghỉ nhân tạo)"
    async def run(self,slot,operation):
        if slot not in self.last:
            raise ValueError("Invalid publisher slot")
        while self.last[slot] is not None:
            remaining=self.last[slot]+self.interval-self.clock()
            if remaining<=0:
                break
            await self.sleep(min(remaining,0.1))
        try:
            result=await operation()
        except BaseException:
            self.last[slot]=self.clock()
            raise
        if result is not None:
            self.last[slot]=self.clock()
        return result

class AckRatePolicy(RatePolicy):
    """RC27: no artificial cross-bot rate interval in ACK mode.

    Telegram FloodWait/SlowMode deadlines remain enforced by the publisher
    admission checks. Per-bot PersonalGap is the only configured local delay.
    """
    def status(self):
        cooldown=max(0,int(self._get("flood_until")-self.clock()))
        proof=max(0,int(self._get("v5_proof_until")-self.clock()))
        gap=self.slot_gap.interval if self.slot_gap is not None else 0.5
        return (f"Khoảng gửi chung: TẮT; cooldown={cooldown}s; "
                f"chờ thử xác minh={proof}s; nghỉ riêng mỗi bot: {gap:g}s")

    def command(self,args):
        if not args:
            return self.status()
        raise ValueError("Khoảng gửi chung đã tắt; dùng /botdelay [giây] để chỉnh riêng từng bot")

    def tick(self,queue):
        # The persisted v4_interval is legacy metadata only in ACK mode.
        # Actual Telegram wait deadlines are persisted independently.
        return None
