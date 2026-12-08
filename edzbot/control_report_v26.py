"""Five-hour automatic Control summary; manual commands remain independent."""
import time

INTERVAL_SECONDS=5*3600
KEY="control_home_next_due_v26"

class PeriodicControlReport:
    def __init__(self,db,show,cooldown,*,clock=time.time):
        self.db=db
        self.show=show
        self.cooldown=cooldown
        self.clock=clock
        # First automatic summary after five hours, and preserve due time on restart.
        with db.tx():
            db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES(?,?)",
                            (KEY,clock()+INTERVAL_SECONDS))
    async def run_once(self):
        now=self.clock()
        if self.cooldown():
            return None
        with self.db.tx():
            due=self.db.conn.execute("SELECT value FROM scanner_control WHERE key=?",
                                     (KEY,)).fetchone()[0]
            if now<due:
                return None
            # Reserve before network I/O. Ambiguous Telegram responses or restarts
            # cannot cause notification spam. No replay of missed reports.
            self.db.conn.execute("UPDATE scanner_control SET value=? WHERE key=?",
                                 (now+INTERVAL_SECONDS,KEY))
        await self.show("home")
        return "sent"
