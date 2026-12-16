"""Durable, bounded ACK handoff using schema-16-compatible additive storage.

An ACKed send is intentionally unconfirmed in V2's publish tables, so an old
runtime can safely reconcile it after rollback. The explicit queue records the
difference between an ACK and an unknown send. No remote retry or deletion.
All reserve/ack/finish methods are invoked inside the caller's transaction.
"""
from __future__ import annotations
import time
import asyncio
from .state_v2 import StateError

class AckQueue:
    def __init__(self,db,*,max_files=8,max_bytes=2*1024**3,clock=time.time,buffered=False,dispatcher=False,recovery=False,flow_control=False,sliced=False):
        if max_files<1 or max_bytes<1:
            raise ValueError("Positive queue capacity required")
        self.db,self.max_files,self.max_bytes,self.clock=db,max_files,max_bytes,clock
        self.buffered=bool(buffered)
        self.dispatcher=bool(dispatcher)
        self.recovery=bool(recovery)
        self.flow_control=bool(flow_control)
        self.sliced=bool(sliced)
        self.schedule_turn=0
        self.pressure_latched=False
        self.preparation=asyncio.Semaphore(2)
        self.wake=asyncio.Event()
        with db.tx():
            db.conn.execute("""CREATE TABLE IF NOT EXISTS publisher_v4_queue(
                token TEXT PRIMARY KEY REFERENCES publish_attempts(token) ON DELETE CASCADE,
                size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
                ack_at REAL, next_verify_at REAL NOT NULL DEFAULT 0,
                failures INTEGER NOT NULL DEFAULT 0 CHECK(failures>=0))""")
            # v21: reversible retirement marker for provably unproven ambiguous
            # tokens. It excludes them from capacity and retry without deleting
            # any claim row (so they can never be resent). See retire_unproven_v1.
            db.conn.execute("""CREATE TABLE IF NOT EXISTS retired_unproven(
                token TEXT PRIMARY KEY, retired_at REAL NOT NULL,
                reason TEXT, journal_sha TEXT NOT NULL)""")
            db.conn.execute("CREATE INDEX IF NOT EXISTS publisher_v4_due ON publisher_v4_queue(next_verify_at,ack_at)")
            # Ordinary indexed materialization, not an expression index: plain
            # SQLite backup/integrity_check does not register our Python UDF.
            db.conn.execute("DROP INDEX IF EXISTS publisher_v4_name")
            db.conn.execute("""CREATE TABLE IF NOT EXISTS publisher_v4_names(
                output_id INTEGER PRIMARY KEY REFERENCES outputs(id) ON DELETE CASCADE,
                name_key TEXT NOT NULL)""")
            db.conn.execute("CREATE INDEX IF NOT EXISTS publisher_v4_name_lookup ON publisher_v4_names(name_key,output_id)")
            db.conn.execute("""CREATE TRIGGER IF NOT EXISTS publisher_v4_names_insert AFTER INSERT ON outputs
                BEGIN INSERT INTO publisher_v4_names VALUES(NEW.id,edz_name_key(NEW.part_key,NEW.path)); END""")
            db.conn.execute("""CREATE TRIGGER IF NOT EXISTS publisher_v4_names_update AFTER UPDATE OF part_key,path ON outputs
                BEGIN UPDATE publisher_v4_names SET name_key=edz_name_key(NEW.part_key,NEW.path) WHERE output_id=NEW.id; END""")
            db.conn.execute("""INSERT OR IGNORE INTO publisher_v4_names(output_id,name_key)
                SELECT id,edz_name_key(part_key,path) FROM outputs""")
            if db.conn.execute("""SELECT 1 FROM outputs o LEFT JOIN publisher_v4_names n ON n.output_id=o.id
                WHERE n.name_key IS NULL OR n.name_key<>edz_name_key(o.part_key,o.path) LIMIT 1""").fetchone():
                raise StateError("V4 filename index inconsistent")
            db.conn.execute("CREATE INDEX IF NOT EXISTS publisher_v4_publish_output ON publish(output_id)")
            db.conn.execute("CREATE INDEX IF NOT EXISTS publisher_v4_update_output ON update_requests(output_id)")
            db.conn.execute("""CREATE TABLE IF NOT EXISTS publisher_v4_confirmed(
                token TEXT PRIMARY KEY REFERENCES publish_attempts(token),
                size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
                ack_at REAL, verified_at REAL NOT NULL)""")
            db.conn.execute("CREATE INDEX IF NOT EXISTS publisher_v4_confirmed_time ON publisher_v4_confirmed(verified_at)")
            self.db.conn.execute("""CREATE TABLE IF NOT EXISTS publisher_v10_dispatch(
                output_id INTEGER PRIMARY KEY REFERENCES outputs(id) ON DELETE CASCADE,
                part_key TEXT NOT NULL UNIQUE, name_key TEXT NOT NULL UNIQUE,
                slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 4),
                source_bytes INTEGER NOT NULL CHECK(source_bytes>0))""")
            self.db.conn.execute("CREATE INDEX IF NOT EXISTS publisher_v10_slot ON publisher_v10_dispatch(slot,output_id)")
            # A rollback to V2 may have confirmed an outstanding token.
            db.conn.execute("DELETE FROM publisher_v4_queue WHERE token IN (SELECT token FROM publish_attempts WHERE stage='posted')")
            # One-time RC4 upgrade: retain ACKs and seed a conservative proof
            # retry deadline from existing rate-limited attempts, not restart time.
            if not db.conn.execute("SELECT 1 FROM scanner_control WHERE key='v5_proof_initialized'").fetchone():
                last=db.conn.execute("""SELECT MAX(p.updated_at) FROM publisher_v4_queue q
                    JOIN publish_attempts a USING(token) JOIN publish p USING(token)
                    WHERE a.reason IN ('FloodPremiumWaitError','FloodWaitError','FloodWait','SlowModeWaitError','SlowModeWait')""").fetchone()[0]
                if last is not None:
                    deadline=max(float(last)+900,self._value("flood_until"))
                    self._max_value("v5_proof_until",deadline)
                    self._max_value("v5_proof_streak",1)
                    self._max_value("v5_proof_last_flood",self._value("flood_until"))
                self._max_value("v5_proof_initialized",1)

    def _value(self,key):
        row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key=?",(key,)).fetchone()
        return float(row[0]) if row else 0.0

    def _max_value(self,key,value):
        self.db.conn.execute("""INSERT INTO scanner_control VALUES(?,?)
            ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)""",(key,value))

    def proof_delay(self):
        return max(0,self._value("v5_proof_until")-self.clock())

    def note_proof_flood(self,deadline):
        """Within caller transaction; pause ALL proof attempts, not just one token.
        Preserve the Telegram deadline independently. Extra local delay prevents
        successive queued items from immediately retrying the same limited API.
        """
        if not self.db.conn.in_transaction:
            raise StateError("Proof cooldown requires transaction")
        streak=min(5,int(self._value("v5_proof_streak"))+1)
        self.db.conn.execute("""INSERT INTO scanner_control VALUES('v5_proof_streak',?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""",(streak,))
        self._max_value("v5_proof_last_flood",deadline)
        self._max_value("v5_proof_until",max(deadline,self.clock()+min(3600,300*2**(streak-1))))

    def _usage(self):
        # v21: retired-unproven tokens do not occupy capacity. The claim rows
        # stay intact, so the output remains fenced against a duplicate send.
        row=self.db.conn.execute("""SELECT count(*),COALESCE(sum(size_bytes),0)
            FROM publisher_v4_queue q
            WHERE NOT EXISTS(SELECT 1 FROM retired_unproven r WHERE r.token=q.token)""").fetchone()
        return int(row[0]),int(row[1])

    def pressure(self):
        """Hysteresis on TOTAL reservations; no removal or capacity expansion."""
        n,b=self._usage()
        if n*4>=3*self.max_files or b*4>=3*self.max_bytes:
            self.pressure_latched=True
        elif n*2<=self.max_files and b*2<=self.max_bytes:
            self.pressure_latched=False
        return self.pressure_latched

    def send_held(self):
        if self.flow_control:
            # Don't accumulate new unverified files during local proof waits.
            # In-flight sends retain the existing hard reservation bounds.
            return bool(self.proof_delay()) or self.pressure()
        return not self.buffered and bool(self.proof_delay())

    def reader_held(self):
        # Only NEW source downloads on the shared proof reader are deferred.
        # Existing streams and server deadline handling are unchanged.
        return self.flow_control and (bool(self.proof_delay()) or self.pressure())

    def can_claim(self):
        if self.send_held():
            return False
        n,b=self._usage()
        active=self.db.conn.execute("""SELECT count(*) FROM publish_attempts a
            WHERE a.stage IN ('preparing','sending') AND NOT EXISTS(
            SELECT 1 FROM publisher_v4_queue q WHERE q.token=a.token)""").fetchone()[0]
        return n+active<self.max_files and b<self.max_bytes

    def reserve(self,token,size):
        if not self.db.conn.in_transaction or size<=0:
            raise StateError("Reservation requires transaction and positive size")
        n,b=self._usage()
        # An oversized permitted file runs only in an otherwise empty queue.
        if n>=self.max_files or (n and b+size>self.max_bytes):
            return False
        self.db.conn.execute("INSERT INTO publisher_v4_queue(token,size_bytes) VALUES(?,?)",(token,size))
        return True

    def ack(self,token,now):
        if not self.db.conn.in_transaction:
            raise StateError("ACK requires transaction")
        if self.db.conn.execute("""UPDATE publisher_v4_queue SET ack_at=?,next_verify_at=?
            WHERE token=? AND ack_at IS NULL""",(now,now,token)).rowcount!=1:
            raise StateError("Missing or repeated ACK reservation")
        if self.db.conn.execute("""UPDATE publish_attempts SET stage='ambiguous',reason='ACK_PENDING_VERIFY'
            WHERE token=? AND stage='sending' AND candidate_message_id>0""",(token,)).rowcount!=1:
            raise StateError("ACK without durable positive candidate")
        if self.db.conn.execute("UPDATE publish SET state='ambiguous',updated_at=? WHERE token=? AND state='claimed'",(now,token)).rowcount!=1:
            raise StateError("Missing publish claim")
        self.wake.set()

    def finish(self,token):
        if not self.db.conn.in_transaction:
            raise StateError("Confirmation requires transaction")
        self.db.conn.execute("""INSERT INTO publisher_v4_confirmed(token,size_bytes,ack_at,verified_at)
            SELECT token,size_bytes,ack_at,? FROM publisher_v4_queue WHERE token=?
            ON CONFLICT(token) DO NOTHING""",(self.clock(),token))
        self.db.conn.execute("DELETE FROM publisher_v4_queue WHERE token=?",(token,))
        # If a token was retired and later positively confirmed, clear the marker.
        self.db.conn.execute("DELETE FROM retired_unproven WHERE token=?",(token,))
        self.db.conn.execute("""INSERT INTO scanner_control VALUES('v5_proof_streak',0)
            ON CONFLICT(key) DO UPDATE SET value=0""")
        self.wake.set()

    def due(self,slot=None,exclude=(),*,normal=False,band=None):
        if self.proof_delay():
            return None
        skip=(" AND q.token NOT IN ("+",".join("?" for _ in exclude)+")") if exclude else ""
        if normal:
            skip+=" AND q.failures=0 AND a.reason='ACK_PENDING_VERIFY'"
        bands={"small":"q.size_bytes<1048576",
               "medium":"q.size_bytes>=1048576 AND q.size_bytes<=10485760",
               "large":"q.size_bytes>10485760"}
        if band is not None:
            skip+=" AND "+bands[band]
        return self.db.conn.execute("""SELECT q.token,a.slot,q.failures FROM publisher_v4_queue q
            JOIN publish_attempts a USING(token) WHERE q.ack_at IS NOT NULL
            AND q.next_verify_at<=? AND a.stage='ambiguous' AND a.candidate_message_id IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM retired_unproven r WHERE r.token=q.token)
            AND (? IS NULL OR a.slot=?)"""+skip+
            " ORDER BY q.next_verify_at,q.ack_at,q.token LIMIT 1",(self.clock(),slot,slot,*exclude)).fetchone()

    def scheduled_due(self,exclude=()):
        """Weighted round-robin across eligible size bands, globally.
        Advance only when an owner actually starts the selected turn.
        Empty bands are skipped; the large band always gets its own turn.
        """
        cycle=("small","small","medium","large")
        for i in range(len(cycle)):
            index=(self.schedule_turn+i)%len(cycle)
            row=self.due(exclude=exclude,normal=True,band=cycle[index])
            if row is not None:
                return row,(index+1)%len(cycle)
        return None,self.schedule_turn

    def yield_proof(self,token,*,recovery=False):
        # Keep all reservation and proof state. Rotate within the band without
        # shortening any pre-existing retry deadline.
        with self.db.tx():
            self.db.conn.execute("""UPDATE publisher_v4_queue SET next_verify_at=MAX(next_verify_at,?)
                WHERE token=?""",(self.clock()+0.25,token))
            if recovery:
                self.db.conn.execute("UPDATE publish SET updated_at=? WHERE token=? AND state='ambiguous'",
                    (self.clock(),token))
        self.wake.set()

    def due_unknown(self,slot=None,exclude=()):
        if self.proof_delay():
            return None
        skip=(" AND q.token NOT IN ("+",".join("?" for _ in exclude)+")") if exclude else ""
        return self.db.conn.execute("""SELECT q.token,a.slot,q.failures FROM publisher_v4_queue q
            JOIN publish_attempts a USING(token) WHERE q.ack_at IS NULL
            AND q.next_verify_at<=? AND a.stage='ambiguous'
            AND NOT EXISTS(SELECT 1 FROM retired_unproven r WHERE r.token=q.token)
            AND (? IS NULL OR a.slot=?)"""+skip+
            " ORDER BY q.next_verify_at,a.started_at,q.token LIMIT 1",(self.clock(),slot,slot,*exclude)).fetchone()

    def recovery_due(self,exclude=()):
        """One eligible uncertain/failed attempt, including pre-V4 history.
        Fresh ACKs are never selected here. All existing retry deadlines stay.
        """
        if self.proof_delay() or self._value("flood_until")>self.clock():
            return None
        skip=(" AND a.token NOT IN ("+",".join("?" for _ in exclude)+")") if exclude else ""
        return self.db.conn.execute("""SELECT a.token,a.slot,q.failures FROM publish_attempts a
            JOIN publish p USING(token) LEFT JOIN publisher_v4_queue q USING(token)
            WHERE a.stage='ambiguous' AND p.state='ambiguous'
            AND NOT EXISTS(SELECT 1 FROM retired_unproven r WHERE r.token=a.token)
            AND (q.token IS NULL OR (q.next_verify_at<=? AND
                (q.ack_at IS NULL OR a.candidate_message_id IS NULL OR q.failures>0
                 OR COALESCE(a.reason,'')<>'ACK_PENDING_VERIFY')))"""+skip+
            " ORDER BY p.updated_at,a.token LIMIT 1",(self.clock(),*exclude)).fetchone()

    def recovery_stats(self):
        row=self.db.conn.execute("""SELECT
            COALESCE(SUM(CASE WHEN a.stage='ambiguous' AND q.ack_at IS NOT NULL
                AND a.candidate_message_id IS NOT NULL AND q.failures=0
                AND a.reason='ACK_PENDING_VERIFY' THEN 1 ELSE 0 END),0),
            COALESCE(SUM(CASE WHEN a.stage='ambiguous' AND NOT (
                q.ack_at IS NOT NULL AND a.candidate_message_id IS NOT NULL
                AND q.failures=0 AND COALESCE(a.reason,'')='ACK_PENDING_VERIFY')
                THEN 1 ELSE 0 END),0)
            FROM publisher_v4_queue q JOIN publish_attempts a USING(token)""").fetchone()
        legacy=self.db.conn.execute("""SELECT count(*) FROM publish_attempts a
            JOIN publish p USING(token) WHERE a.stage='ambiguous' AND p.state='ambiguous'
            AND NOT EXISTS(SELECT 1 FROM publisher_v4_queue q WHERE q.token=a.token)""").fetchone()[0]
        return {"v15_recovery_enabled":self.recovery,"v15_normal_ack":int(row[0]),
            "v15_recovery_reserved":int(row[1]),"v15_recovery_legacy":int(legacy),
            "v15_recovery_wait_seconds":max(0,round(self._value("v15_next_recovery")-self.clock()))}

    def defer(self,token,failures):
        with self.db.tx():
            self.db.conn.execute("""UPDATE publisher_v4_queue SET failures=failures+1,next_verify_at=?
                WHERE token=?""",(max(self._value("v5_proof_until"),self._value("flood_until"),
                    self.clock()+min(3600,60*2**min(failures,6))),token))

    def stats(self):
        n,b=self._usage()
        pending=self.db.conn.execute("SELECT count(*) FROM publisher_v4_queue WHERE ack_at IS NOT NULL").fetchone()[0]
        now=self.clock()
        confirmed=self.db.conn.execute("""SELECT count(*),COALESCE(sum(size_bytes),0)
            FROM publisher_v4_confirmed WHERE verified_at>=? AND ack_at IS NOT NULL""",(now-3600,)).fetchone()
        ack_hour=self.db.conn.execute("""SELECT count(*) FROM (
            SELECT token FROM publisher_v4_queue WHERE ack_at>=?
            UNION SELECT token FROM publisher_v4_confirmed WHERE ack_at>=?
            )""",(now-3600,now-3600)).fetchone()[0]
        day=self.db.conn.execute("""SELECT count(*) FROM publisher_v4_confirmed
            WHERE verified_at>=? AND ack_at IS NOT NULL""",(now-86400,)).fetchone()[0]
        slots={str(i):0 for i in range(1,5)}
        if self.dispatcher:
            for slot,count in self.db.conn.execute("SELECT slot,count(*) FROM publisher_v10_dispatch GROUP BY slot"):
                slots[str(slot)]=count
        bands=self.db.conn.execute("""SELECT
            COALESCE(sum(CASE WHEN size_bytes<1048576 THEN 1 ELSE 0 END),0),
            COALESCE(sum(CASE WHEN size_bytes>=1048576 AND size_bytes<=10485760 THEN 1 ELSE 0 END),0),
            COALESCE(sum(CASE WHEN size_bytes>10485760 THEN 1 ELSE 0 END),0)
            FROM publisher_v4_queue WHERE ack_at IS NOT NULL""").fetchone()
        retired=self.db.conn.execute("SELECT count(*) FROM retired_unproven").fetchone()[0]
        return {**self.recovery_stats(),"v21_retired_unproven":int(retired),"v17_sliced":self.sliced,
            "v17_ack_small":int(bands[0]),"v17_ack_medium":int(bands[1]),"v17_ack_large":int(bands[2]),
            "v16_flow_control":self.flow_control,
            "v16_pressure_hold":self.pressure() if self.flow_control else False,
            "v16_send_held":self.send_held(),"v16_reader_held":self.reader_held(),
            "v10_dispatch":self.dispatcher,"v10_waiting_by_slot":slots,"v4_reserved":n,"v4_reserved_bytes":b,"v4_ack_pending":pending,
            "v5_proof_retry_seconds":int(self.proof_delay()),
            "v7_buffered":self.buffered,"v7_ack_last_hour":ack_hour,
            "v7_queue_max_files":self.max_files,"v7_queue_max_bytes":self.max_bytes,
            "v4_verified_last_hour":confirmed[0],"v4_verified_bytes_last_hour":confirmed[1],
            "v4_verified_last_day":day}

class VerificationWorker:
    """One worker under the exclusive runtime owner; reuses V2 positive proof."""
    def __init__(self,queue,publishers):
        self.queue=queue
        self.by_slot={p.slot:p for p in publishers}

    async def run_once(self):
        row=self.queue.due()
        if row is None:
            return None
        p=self.by_slot[row["slot"]]
        if p._cooldown():
            return None
        result=await p.reconcile(row["token"])
        if result!="posted":
            self.queue.defer(row["token"],row["failures"])
        return result

class PublisherLane:
    """Own only this slot's ACK/uncertain requests and trigger safe cleanup.

    Upload worker remains independent of this lane's proof worker. All lanes
    use the existing shared reader proof lock and persisted cooldown. Cleanup
    happens outside that lock and may be retried by maintenance if blocked.
    """
    def __init__(self,queue,publisher,proof_lock,cleanup,writer=None):
        self.queue,self.publisher=queue,publisher
        self.proof_lock,self.cleanup=proof_lock,cleanup
        self.writer=writer

    async def run_once(self):
        p=self.publisher
        if p._cooldown() or self.queue.proof_delay():
            return None
        async with self.proof_lock:
            if p._cooldown() or self.queue.proof_delay():
                return None
            exclude=self.writer.tokens() if self.writer is not None else ()
            if self.queue.sliced:
                row,next_turn=self.queue.scheduled_due(exclude)
                if row is None or row["slot"]!=p.slot:
                    return None
                self.queue.schedule_turn=next_turn
            else:
                row=self.queue.due(p.slot,exclude,normal=self.queue.recovery)
            if row is None and not self.queue.recovery:
                # Give the owner's positive ACKs priority; unknown requests
                # retain their token and their durable retry deadline.
                row=self.queue.due_unknown(p.slot,exclude)
            if row is None:
                return None
            token=row["token"]
            result=await p.reconcile(token,receipt_sink=self.writer.submit if self.writer is not None else None,
                slice_proof=self.queue.sliced)
            if result=="proof_yield":
                self.queue.yield_proof(token)
                return result
            if result=="buffered":
                return result
            if result!="posted":
                self.queue.defer(token,row["failures"])
                return result
            # The receipt transaction has committed. Re-read ownership and
            # stage, not merely the return value, before requesting cleanup.
            confirmed=p._get(token)
            if confirmed["stage"]!="posted" or confirmed["state"]!="posted":
                raise StateError("Lane receipt not committed")
            path=confirmed["path"]
        # Never hold the reader lock during a filesystem operation.
        # Existing Cleanup.clean rechecks ALL aliases, parents, receipts,
        # hashes and durable delete intent. A crash here is safe: fallback
        # maintenance discovers the already-confirmed output from SQLite.
        await self.cleanup(p.slot,path)
        return result


class RecoveryWorker:
    """Single bounded read-only recovery lane; never sends or releases claims.
    Prefer fresh ACKs across ALL slots. Retry one old record per 300 seconds
    globally, with a durable start deadline, not a burst on restart.
    RC16 allows this single scheduled recovery at high total pressure,
    even if fresh ACKs are waiting, to avoid starvation.
    """
    def __init__(self,queue,publishers,proof_lock,cleanup,writer=None,*,interval=300):
        if interval<300:
            raise ValueError("Recovery interval must be at least 300s")
        self.queue,self.by_slot=queue,{p.slot:p for p in publishers}
        self.lock,self.cleanup,self.writer=proof_lock,cleanup,writer
        self.interval=interval

    async def run_once(self):
        q=self.queue
        if q.proof_delay() or q._value("flood_until")>q.clock():
            return None
        async with self.lock:
            if q.proof_delay() or q._value("flood_until")>q.clock():
                return None
            if q._value("v15_next_recovery")>q.clock():
                return None
            exclude=self.writer.tokens() if self.writer is not None else ()
            fresh=q.due(exclude=exclude,normal=True) is not None
            if fresh and not (q.flow_control and q.pressure()):
                return None
            row=q.recovery_due(exclude)
            if row is None:
                return None
            p=self.by_slot[row["slot"]]
            if p._cooldown():
                return None
            token=row["token"]
            with q.db.tx():
                q._max_value("v15_next_recovery",q.clock()+self.interval)
            # Legacy tokens also go through the durable receipt writer.
            # A negative lookup remains ambiguous and its local bytes stay.
            result=await p.reconcile(token,receipt_sink=self.writer.submit if self.writer is not None else None,
                slice_proof=q.sliced)
            if result=="proof_yield":
                q.yield_proof(token,recovery=True)
                return result
            if result=="buffered":
                return result
            if result!="posted":
                if row["failures"] is not None:
                    q.defer(token,row["failures"])
                return result
            confirmed=p._get(token)
            if confirmed["stage"]!="posted" or confirmed["state"]!="posted":
                raise StateError("Recovery receipt not committed")
            path=confirmed["path"]
        await self.cleanup(p.slot,path)
        return result


class Dispatcher:
    """Bounded persistent ownership of unsent outputs. No network or copies.
    Active and uncertain sends remain governed by publish_attempts/ACK queue.
    Assignment is a scheduling hint, revalidated under the claim transaction.
    """
    def __init__(self,queue,publishers,depth=4):
        if not queue.dispatcher or depth<1 or not publishers:
            raise ValueError("Invalid dispatcher")
        self.queue,self.db,self.pubs,self.depth=queue,queue.db,tuple(publishers),depth
        if any(not p.filename_only or p.ack_queue is not queue for p in self.pubs):
            raise ValueError("Dispatcher requires shared filename policy")

    def fill(self):
        if not self.queue.can_claim():
            return 0
        with self.db.tx():
            p=self.pubs[0]
            part=p._ready()
            raw=p.preserve_archive and p._ready(original=True)
            if not (part or raw) or p._cooldown():
                return 0
            # Revalidate waiting entries after inventory catch-up, manual update,
            # rollback or changes to outputs. No active claim can be reassigned.
            counts={}
            sizes={}
            for pub in self.pubs:
                valid={r["id"] for r in pub.candidates(part,raw,assignment="owned",limit=self.depth)}
                for row in self.db.conn.execute("SELECT output_id FROM publisher_v10_dispatch WHERE slot=?",(pub.slot,)).fetchall():
                    if row[0] not in valid:
                        self.db.conn.execute("DELETE FROM publisher_v10_dispatch WHERE output_id=?",(row[0],))
                n,b=self.db.conn.execute("SELECT count(*),COALESCE(sum(source_bytes),0) FROM publisher_v10_dispatch WHERE slot=?",(pub.slot,)).fetchone()
                counts[pub.slot],sizes[pub.slot]=n,b
            available=sum(self.depth-n for n in counts.values())
            if available<=0:
                return 0
            added=0
            # Source size is only a balancing estimate, never a delivery proof.
            # SQL uniqueness prevents assigning aliases to different queues.
            for row in p.candidates(part,raw,assignment="unassigned",limit=available*4):
                slots=[s for s,n in counts.items() if n<self.depth]
                if not slots:
                    break
                slot=min(slots,key=lambda s:(counts[s],sizes[s],s))
                key=self.db.conn.execute("SELECT name_key FROM publisher_v4_names WHERE output_id=?",(row["id"],)).fetchone()[0]
                n=self.db.conn.execute("INSERT OR IGNORE INTO publisher_v10_dispatch VALUES(?,?,?,?,?)",
                    (row["id"],row["part_key"],key,slot,row["source_bytes"])).rowcount
                if n:
                    counts[slot]+=1
                    sizes[slot]+=row["source_bytes"]
                    added+=1
            return added
