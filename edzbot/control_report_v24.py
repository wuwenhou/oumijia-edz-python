"""RC24 control reporting cadence, independent of internal monitoring.

Only the existing authenticated ControlUI sends Telegram messages.
Persist a reservation before sending to avoid duplicate reports on restart.
An uncertain/failed send consumes the interval; no rapid automatic retries.
"""
from __future__ import annotations

import os
import time


REPORT_KEY = "v24_control_report_last_attempt"


def report_interval(env=None):
    env = os.environ if env is None else env
    value = env.get("EDZ_CONTROL_REPORT_HOURS", "2")
    if value not in ("2", "5"):
        raise ValueError("EDZ_CONTROL_REPORT_HOURS must be 2 or 5")
    return int(value) * 3600


class ReportCadence:
    def __init__(self, db, *, interval, clock=time.time):
        if interval not in (7200, 18000):
            raise ValueError("Invalid control report cadence")
        self.db, self.interval, self.clock = db, interval, clock
        with db.tx():
            db.conn.execute("INSERT OR IGNORE INTO scanner_control VALUES(?,?)",
                            (REPORT_KEY, clock()))

    def reserve(self):
        """Persist the attempt before the network call; no wait reset on restart."""
        now = self.clock()
        with self.db.tx():
            return self.db.conn.execute("""UPDATE scanner_control SET value=?
                WHERE key=? AND value<=?""",
                (now, REPORT_KEY, now-self.interval)).rowcount == 1
