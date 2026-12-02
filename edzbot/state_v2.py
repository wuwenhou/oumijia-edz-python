"""Phase 1 durable state foundation. No Telegram or legacy worker side effects."""
from __future__ import annotations

import sqlite3
from .limits_v2 import MAX_GROUP
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS = (
    (
        "CREATE TABLE sources(chat_id INTEGER PRIMARY KEY CHECK(chat_id<0), enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)), checkpoint INTEGER NOT NULL DEFAULT 0 CHECK(checkpoint>=0))",
        """CREATE TABLE source_files(chat_id INTEGER NOT NULL REFERENCES sources(chat_id), message_id INTEGER NOT NULL CHECK(message_id>0), name TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('edz','7z','volume')), size_bytes INTEGER NOT NULL CHECK(size_bytes>0), PRIMARY KEY(chat_id,message_id))""",
        """CREATE TABLE jobs(id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, stage TEXT NOT NULL CHECK(stage IN ('download','process')), state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','active','done','held')), token TEXT, path TEXT, UNIQUE(chat_id,message_id,stage), FOREIGN KEY(chat_id,message_id) REFERENCES source_files(chat_id,message_id), CHECK((state='active')=(token IS NOT NULL)))""",
        "CREATE INDEX jobs_queue ON jobs(stage,state,id)",
        """CREATE TABLE destination(chat_id INTEGER PRIMARY KEY, complete INTEGER NOT NULL DEFAULT 0 CHECK(complete IN (0,1)), highwater INTEGER NOT NULL DEFAULT 0 CHECK(highwater>=0), CHECK(chat_id<0))""",
        """CREATE TABLE parts(part_key TEXT PRIMARY KEY CHECK(length(part_key)>0))""",
        """CREATE TABLE outputs(id INTEGER PRIMARY KEY, part_key TEXT NOT NULL REFERENCES parts(part_key), chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL CHECK(length(sha256)=64), UNIQUE(chat_id,message_id,part_key), FOREIGN KEY(chat_id,message_id) REFERENCES source_files(chat_id,message_id))""",
        """CREATE TABLE publish(part_key TEXT PRIMARY KEY REFERENCES parts(part_key), destination_id INTEGER NOT NULL REFERENCES destination(chat_id), output_id INTEGER NOT NULL REFERENCES outputs(id), state TEXT NOT NULL CHECK(state IN ('claimed','ambiguous','posted')), token TEXT NOT NULL UNIQUE, updated_at REAL NOT NULL)""",
        """CREATE TABLE receipts(destination_id INTEGER NOT NULL REFERENCES destination(chat_id), message_id INTEGER NOT NULL CHECK(message_id>0), part_key TEXT NOT NULL REFERENCES parts(part_key), origin TEXT NOT NULL CHECK(origin IN ('inventory','upload')), PRIMARY KEY(destination_id,message_id,part_key))""",
        "CREATE INDEX receipts_part ON receipts(destination_id,part_key)",
    ),
    (
        """CREATE TABLE inventory_unresolved(destination_id INTEGER NOT NULL REFERENCES destination(chat_id), message_id INTEGER NOT NULL CHECK(message_id>0), reason TEXT NOT NULL, PRIMARY KEY(destination_id,message_id))""",
        "CREATE INDEX outputs_part ON outputs(part_key,id)",
        "UPDATE destination SET complete=0",
    ),
    (
        """CREATE TABLE source_scan_status(chat_id INTEGER PRIMARY KEY REFERENCES sources(chat_id), initial_complete INTEGER NOT NULL DEFAULT 0 CHECK(initial_complete IN (0,1)), snapshot_id INTEGER CHECK(snapshot_id>=0), last_success REAL, last_error TEXT)""",
        """CREATE TABLE scanner_control(key TEXT PRIMARY KEY, value REAL NOT NULL)""",
    ),
    (
        """CREATE TABLE inventory_progress(chat_id INTEGER PRIMARY KEY REFERENCES destination(chat_id), cursor INTEGER NOT NULL DEFAULT 0 CHECK(cursor>=0), snapshot INTEGER CHECK(snapshot>=0), exhausted INTEGER NOT NULL DEFAULT 0 CHECK(exhausted IN (0,1)))""",
        "UPDATE destination SET complete=0",
    ),
    (
        """CREATE TABLE download_state(job_id INTEGER PRIMARY KEY REFERENCES jobs(id), document_id INTEGER, durable_bytes INTEGER NOT NULL DEFAULT 0 CHECK(durable_bytes>=0), prefix_sha TEXT, final_sha TEXT, attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0, reason TEXT, reserved_bytes INTEGER NOT NULL DEFAULT 0 CHECK(reserved_bytes>=0))""",
        """CREATE TABLE volume_plan(chat_id INTEGER NOT NULL REFERENCES sources(chat_id), group_name TEXT NOT NULL, member_count INTEGER NOT NULL CHECK(member_count>0), total_bytes INTEGER NOT NULL CHECK(total_bytes>0), PRIMARY KEY(chat_id,group_name))""",
        """CREATE TABLE volume_plan_members(job_id INTEGER PRIMARY KEY REFERENCES jobs(id), chat_id INTEGER NOT NULL, group_name TEXT NOT NULL, volume_index INTEGER NOT NULL CHECK(volume_index>0), FOREIGN KEY(chat_id,group_name) REFERENCES volume_plan(chat_id,group_name), UNIQUE(chat_id,group_name,volume_index))""",
    ),
    (
        "ALTER TABLE volume_plan ADD COLUMN admitted INTEGER NOT NULL DEFAULT 0 CHECK(admitted IN (0,1))",
    ),
    (
        """CREATE TABLE process_plan(job_id INTEGER PRIMARY KEY REFERENCES jobs(id), input_sha TEXT NOT NULL, member_count INTEGER NOT NULL CHECK(member_count>0))""",
        """CREATE TABLE process_members(job_id INTEGER NOT NULL REFERENCES process_plan(job_id), ordinal INTEGER NOT NULL, name TEXT NOT NULL, size_bytes INTEGER NOT NULL CHECK(size_bytes>0), state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','done','held')), reason TEXT, PRIMARY KEY(job_id,ordinal), UNIQUE(job_id,name))""",
        """CREATE TABLE member_parts(job_id INTEGER NOT NULL, ordinal INTEGER NOT NULL, part_key TEXT NOT NULL REFERENCES parts(part_key), output_id INTEGER NOT NULL REFERENCES outputs(id), PRIMARY KEY(job_id,ordinal,part_key), FOREIGN KEY(job_id,ordinal) REFERENCES process_members(job_id,ordinal))""",
        """CREATE TABLE process_reservation(job_id INTEGER PRIMARY KEY REFERENCES jobs(id), bytes INTEGER NOT NULL CHECK(bytes>=0))""",
    ),
    (
        """CREATE TABLE output_validation(output_id INTEGER PRIMARY KEY REFERENCES outputs(id), sha256 TEXT NOT NULL, generated INTEGER NOT NULL CHECK(generated IN (0,1)), approval TEXT)""",
        """CREATE TABLE publisher_accounts(slot INTEGER PRIMARY KEY CHECK(slot IN (1,2)), account_id INTEGER NOT NULL UNIQUE CHECK(account_id>0))""",
        """CREATE TABLE publish_policy(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)))""",
        "INSERT INTO publish_policy(id) VALUES(1)",
        """CREATE TABLE publish_attempts(token TEXT PRIMARY KEY REFERENCES publish(token), slot INTEGER NOT NULL REFERENCES publisher_accounts(slot), stage TEXT NOT NULL CHECK(stage IN ('preparing','sending','ambiguous','held','posted')), candidate_message_id INTEGER CHECK(candidate_message_id>0), reason TEXT, started_at REAL NOT NULL)""",
        "CREATE UNIQUE INDEX publish_active_slot ON publish_attempts(slot) WHERE stage IN ('preparing','sending')",
    ),
    (
        """CREATE TABLE upload_proofs(destination_id INTEGER NOT NULL, message_id INTEGER NOT NULL, part_key TEXT NOT NULL, sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL CHECK(size_bytes>0), PRIMARY KEY(destination_id,message_id,part_key), FOREIGN KEY(destination_id,message_id,part_key) REFERENCES receipts(destination_id,message_id,part_key))""",
        """CREATE TABLE cleanup_journal(path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL CHECK(size_bytes>0), device INTEGER NOT NULL, inode INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('pending','cleaned','held')), reason TEXT, updated_at REAL NOT NULL)""",
        """CREATE TABLE runtime_control(id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1)))""",
        "INSERT INTO runtime_control(id) VALUES(1)",
        """CREATE TABLE worker_heartbeats(worker TEXT PRIMARY KEY, state TEXT NOT NULL, last_seen REAL NOT NULL)""",
        """CREATE TABLE incidents(id INTEGER PRIMARY KEY, worker TEXT NOT NULL, reason TEXT NOT NULL, created_at REAL NOT NULL, resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1)))""",
    ),
    (
        """CREATE TABLE manual_sources(chat_id INTEGER PRIMARY KEY REFERENCES sources(chat_id))""",
        """CREATE TABLE control_events(chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, sender_id INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('running','done','failed')), result TEXT, PRIMARY KEY(chat_id,message_id))""",
        """CREATE TABLE update_requests(id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, part_key TEXT NOT NULL REFERENCES parts(part_key), requested_by INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'requested' CHECK(state IN ('requested','authorized','preparing','sending','ambiguous','held','posted')), output_id INTEGER REFERENCES outputs(id), sha256 TEXT, token TEXT UNIQUE, slot INTEGER REFERENCES publisher_accounts(slot), candidate_message_id INTEGER CHECK(candidate_message_id>0), reason TEXT, created_at REAL NOT NULL, UNIQUE(chat_id,message_id,part_key), FOREIGN KEY(chat_id,message_id) REFERENCES source_files(chat_id,message_id))""",
        "CREATE UNIQUE INDEX update_pending_part ON update_requests(part_key) WHERE state<>'posted'",
        "CREATE UNIQUE INDEX update_active_slot ON update_requests(slot) WHERE state IN ('preparing','sending')",
    ),
    (
        """CREATE TABLE source_backups(request_key TEXT PRIMARY KEY, origin TEXT NOT NULL CHECK(origin IN ('monthly','manual')), requested_by INTEGER, state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','running','done','failed')), source_commit TEXT, snapshot_commit TEXT, attempts INTEGER NOT NULL DEFAULT 0, requested_at REAL NOT NULL, finished_at REAL, reason TEXT)""",
    ),
    (
        "UPDATE publish_policy SET enabled=0",
        "UPDATE runtime_control SET paused=1 WHERE EXISTS(SELECT 1 FROM publisher_accounts) OR EXISTS(SELECT 1 FROM jobs)",
        "ALTER TABLE publish_attempts RENAME TO publish_attempts_v11",
        "ALTER TABLE update_requests RENAME TO update_requests_v11",
        "ALTER TABLE publisher_accounts RENAME TO publisher_accounts_v11",
        """CREATE TABLE publisher_accounts(slot INTEGER PRIMARY KEY CHECK(slot IN (1,2,3)), account_id INTEGER NOT NULL UNIQUE CHECK(account_id>0))""",
        "INSERT INTO publisher_accounts SELECT * FROM publisher_accounts_v11",
        """CREATE TABLE publish_attempts(token TEXT PRIMARY KEY REFERENCES publish(token), slot INTEGER NOT NULL REFERENCES publisher_accounts(slot), stage TEXT NOT NULL CHECK(stage IN ('preparing','sending','ambiguous','held','posted')), candidate_message_id INTEGER CHECK(candidate_message_id>0), reason TEXT, started_at REAL NOT NULL)""",
        """CREATE TABLE update_requests(id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, part_key TEXT NOT NULL REFERENCES parts(part_key), requested_by INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'requested' CHECK(state IN ('requested','authorized','preparing','sending','ambiguous','held','posted')), output_id INTEGER REFERENCES outputs(id), sha256 TEXT, token TEXT UNIQUE, slot INTEGER REFERENCES publisher_accounts(slot), candidate_message_id INTEGER CHECK(candidate_message_id>0), reason TEXT, created_at REAL NOT NULL, UNIQUE(chat_id,message_id,part_key), FOREIGN KEY(chat_id,message_id) REFERENCES source_files(chat_id,message_id))""",
        "INSERT INTO publish_attempts SELECT * FROM publish_attempts_v11",
        "INSERT INTO update_requests SELECT * FROM update_requests_v11",
        "DROP TABLE publish_attempts_v11",
        "DROP TABLE update_requests_v11",
        "DROP TABLE publisher_accounts_v11",
        "CREATE UNIQUE INDEX publish_active_slot ON publish_attempts(slot) WHERE stage IN ('preparing','sending')",
        "CREATE UNIQUE INDEX update_pending_part ON update_requests(part_key) WHERE state<>'posted'",
        "CREATE UNIQUE INDEX update_active_slot ON update_requests(slot) WHERE state IN ('preparing','sending')",
    ),
    (
        "UPDATE publish_policy SET enabled=0",
        "UPDATE runtime_control SET paused=1 WHERE EXISTS(SELECT 1 FROM publisher_accounts) OR EXISTS(SELECT 1 FROM jobs)",
        "ALTER TABLE publish_attempts RENAME TO publish_attempts_v12",
        "ALTER TABLE update_requests RENAME TO update_requests_v12",
        "ALTER TABLE publisher_accounts RENAME TO publisher_accounts_v12",
        """CREATE TABLE publisher_accounts(slot INTEGER PRIMARY KEY CHECK(slot IN (1,2,3,4)), account_id INTEGER NOT NULL UNIQUE CHECK(account_id>0))""",
        "INSERT INTO publisher_accounts SELECT * FROM publisher_accounts_v12",
        """CREATE TABLE publish_attempts(token TEXT PRIMARY KEY REFERENCES publish(token), slot INTEGER NOT NULL REFERENCES publisher_accounts(slot), stage TEXT NOT NULL CHECK(stage IN ('preparing','sending','ambiguous','held','posted')), candidate_message_id INTEGER CHECK(candidate_message_id>0), reason TEXT, started_at REAL NOT NULL)""",
        """CREATE TABLE update_requests(id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, part_key TEXT NOT NULL REFERENCES parts(part_key), requested_by INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'requested' CHECK(state IN ('requested','authorized','preparing','sending','ambiguous','held','posted')), output_id INTEGER REFERENCES outputs(id), sha256 TEXT, token TEXT UNIQUE, slot INTEGER REFERENCES publisher_accounts(slot), candidate_message_id INTEGER CHECK(candidate_message_id>0), reason TEXT, created_at REAL NOT NULL, UNIQUE(chat_id,message_id,part_key), FOREIGN KEY(chat_id,message_id) REFERENCES source_files(chat_id,message_id))""",
        "INSERT INTO publish_attempts SELECT * FROM publish_attempts_v12",
        "INSERT INTO update_requests SELECT * FROM update_requests_v12",
        "DROP TABLE publish_attempts_v12",
        "DROP TABLE update_requests_v12",
        "DROP TABLE publisher_accounts_v12",
        "CREATE UNIQUE INDEX publish_active_slot ON publish_attempts(slot) WHERE stage IN ('preparing','sending')",
        "CREATE UNIQUE INDEX update_pending_part ON update_requests(part_key) WHERE state<>'posted'",
        "CREATE UNIQUE INDEX update_active_slot ON update_requests(slot) WHERE state IN ('preparing','sending')",
    ),
    (
        """CREATE TABLE inventory_caption_evidence(
            destination_id INTEGER NOT NULL, message_id INTEGER NOT NULL, part_key TEXT NOT NULL,
            PRIMARY KEY(destination_id,message_id,part_key),
            FOREIGN KEY(destination_id,message_id,part_key) REFERENCES receipts(destination_id,message_id,part_key))""",
        "UPDATE publish_policy SET enabled=0",
        "UPDATE runtime_control SET paused=1",
    ),
    (
        """CREATE TABLE filename_inventory(destination_id INTEGER PRIMARY KEY REFERENCES destination(chat_id),
            cursor INTEGER NOT NULL DEFAULT 0, complete INTEGER NOT NULL DEFAULT 0 CHECK(complete IN (0,1)))""",
        """CREATE TABLE archive_member_skips(job_id INTEGER NOT NULL, ordinal INTEGER NOT NULL, name_key TEXT NOT NULL REFERENCES parts(part_key),
            PRIMARY KEY(job_id,ordinal), FOREIGN KEY(job_id,ordinal) REFERENCES process_members(job_id,ordinal))""",
        """CREATE TABLE archive_superseded_members(job_id INTEGER NOT NULL, ordinal INTEGER NOT NULL, part_key TEXT NOT NULL, output_id INTEGER NOT NULL REFERENCES outputs(id),
            PRIMARY KEY(job_id,ordinal,part_key))""",
        "UPDATE publish_policy SET enabled=0",
        "UPDATE runtime_control SET paused=1",
    ),
    (
        """CREATE TABLE caption_fill_queue(destination_id INTEGER NOT NULL REFERENCES destination(chat_id),
            message_id INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','done','held')),
            reason TEXT, PRIMARY KEY(destination_id,message_id))""",
        "UPDATE publish_policy SET enabled=0",
        "UPDATE runtime_control SET paused=1",
    ),
)


class StateError(RuntimeError):
    pass


class StateV2:
    """One connection per worker. New dedicated DB; legacy data is never rewritten."""

    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.conn.row_factory = sqlite3.Row
        from .filename_inventory_v2 import publication_name_key
        self.conn.create_function('edz_name_key',2,publication_name_key,deterministic=True)
        try:
            self.conn.execute('PRAGMA busy_timeout=5000')
            self.conn.execute('PRAGMA foreign_keys=ON')
            self.conn.execute('PRAGMA synchronous=FULL')
            version = self.conn.execute('PRAGMA user_version').fetchone()[0]
            if version!=len(MIGRATIONS):
                with self.tx():
                    version = self.conn.execute('PRAGMA user_version').fetchone()[0]
                    tables = self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
                    if version > len(MIGRATIONS) or (version == 0 and tables):
                        raise StateError('Unknown or legacy database; use a new state-v2.sqlite3')
                    for i in range(version, len(MIGRATIONS)):
                        for sql in MIGRATIONS[i]:
                            self.conn.execute(sql)
                        self.conn.execute(f'PRAGMA user_version={i+1}')
            if (self.conn.execute('PRAGMA journal_mode').fetchone()[0] != 'wal'
                and self.conn.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal'):
                raise StateError('WAL unavailable')
        except BaseException:
            self.conn.close()
            raise

    @contextmanager
    def tx(self):
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.conn.execute('COMMIT')
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute('ROLLBACK')
            raise

    def close(self):
        self.conn.close()

    def add_source(self, chat_id: int):
        with self.tx():
            if chat_id >= 0 or self.conn.execute('SELECT 1 FROM destination WHERE chat_id=?',(chat_id,)).fetchone():
                raise StateError('Invalid source or source equals destination')
            self.conn.execute('INSERT OR IGNORE INTO sources(chat_id) VALUES(?)', (chat_id,))

    def scan_batch(self, chat_id: int, files: list[tuple], checkpoint: int):
        """Commit complete scan page and cursor together; caller owns scan ordering."""
        with self.tx():
            source = self.conn.execute('SELECT * FROM sources WHERE chat_id=? AND enabled=1', (chat_id,)).fetchone()
            if source is None or checkpoint < source['checkpoint']:
                raise StateError('Source disabled, unknown, or checkpoint regression')
            for mid, name, kind, size in files:
                if not name or mid <= 0 or size <= 0 or kind not in ('edz','7z','volume'):
                    raise StateError('Invalid file metadata')
                if mid > checkpoint:
                    raise StateError('Message exceeds checkpoint')
                old = self.conn.execute('SELECT name,kind,size_bytes FROM source_files WHERE chat_id=? AND message_id=?', (chat_id, mid)).fetchone()
                if old is not None and tuple(old) != (name, kind, size):
                    raise StateError('Source metadata changed; review required')
                self.conn.execute('INSERT OR IGNORE INTO source_files VALUES(?,?,?,?,?)', (chat_id, mid, name, kind, size))
                self.conn.execute("INSERT OR IGNORE INTO jobs(chat_id,message_id,stage,state) VALUES(?,?,'download',?)", (chat_id,mid,'held' if size > MAX_GROUP else 'queued'))
            self.conn.execute('UPDATE sources SET checkpoint=? WHERE chat_id=?', (checkpoint,chat_id))

    def queue_process(self, chat_id: int, message_id: int):
        """Only standalone files here; multipart completeness is a later module."""
        with self.tx():
            row = self.conn.execute("SELECT f.kind FROM source_files f JOIN jobs j USING(chat_id,message_id) WHERE f.chat_id=? AND f.message_id=? AND j.stage='download' AND j.state='done'", (chat_id,message_id)).fetchone()
            if row is None or row['kind']=='volume':
                raise StateError('Download not done or multipart requires group validation')
            self.conn.execute("INSERT OR IGNORE INTO jobs(chat_id,message_id,stage) VALUES(?,?,'process')", (chat_id,message_id))

    def claim_job(self, stage: str):
        if stage not in ('download','process'):
            raise ValueError('Invalid stage')
        with self.tx():
            if stage=='download' and self.conn.execute("SELECT count(*) FROM jobs WHERE stage='download' AND state='active'").fetchone()[0]>=3:
                return None
            row = self.conn.execute("SELECT j.*,f.size_bytes,f.name,f.kind FROM jobs j JOIN source_files f USING(chat_id,message_id) JOIN sources s USING(chat_id) WHERE j.stage=? AND j.state='queued' AND s.enabled=1 ORDER BY f.size_bytes,j.id LIMIT 1", (stage,)).fetchone()
            if row is None:
                return None
            token = uuid.uuid4().hex
            self.conn.execute("UPDATE jobs SET state='active',token=? WHERE id=?", (token,row['id']))
            return dict(row, state='active', token=token)

    def finish_job(self, job_id: int, token: str, path: str):
        if not path:
            raise ValueError('Missing verified path')
        with self.tx():
            if self.conn.execute("UPDATE jobs SET state='done',token=NULL,path=? WHERE id=? AND token=? AND state='active' AND stage='download'", (path,job_id,token)).rowcount!=1:
                raise StateError('Stale job claim')

    def bind_destination(self, chat_id: int):
        with self.tx():
            if chat_id >= 0 or self.conn.execute('SELECT 1 FROM sources WHERE chat_id=?',(chat_id,)).fetchone():
                raise StateError('Invalid destination or destination equals source')
            row = self.conn.execute('SELECT chat_id FROM destination').fetchone()
            if row is not None and row[0]!=chat_id:
                raise StateError('Destination change requires explicit migration')
            self.conn.execute('INSERT OR IGNORE INTO destination(chat_id) VALUES(?)', (chat_id,))

    def inventory_record(self, destination_id: int, message_id: int, part_keys: list[str], *, unresolved: str | None=None):
        """Only verified manifest keys; filenames are not evidence."""
        with self.tx():
            if self.conn.execute('SELECT 1 FROM destination WHERE chat_id=? AND complete=0',(destination_id,)).fetchone() is None:
                raise StateError('Inventory not open')
            if unresolved or not part_keys:
                self.conn.execute('INSERT OR REPLACE INTO inventory_unresolved VALUES(?,?,?)', (destination_id,message_id,unresolved or 'No verified part'))
                return
            for part in set(part_keys):
                self._part(part)
                self.conn.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,'inventory')",(destination_id,message_id,part))
            self.conn.execute('DELETE FROM inventory_unresolved WHERE destination_id=? AND message_id=?',(destination_id,message_id))

    def complete_inventory(self, destination_id: int, highwater: int, *, full_scan_verified: bool=False):
        """Caller must establish full coverage; Phase 3 scanner not yet implemented."""
        with self.tx():
            if not full_scan_verified or self.conn.execute('SELECT 1 FROM inventory_unresolved WHERE destination_id=?',(destination_id,)).fetchone():
                raise StateError('Incomplete or unresolved inventory')
            if self.conn.execute('SELECT 1 FROM receipts WHERE destination_id=? AND message_id>?',(destination_id,highwater)).fetchone():
                raise StateError('Highwater below observed receipts')
            if self.conn.execute('UPDATE destination SET complete=1,highwater=? WHERE chat_id=? AND complete=0',(highwater,destination_id)).rowcount!=1:
                raise StateError('Destination not open')

    def _part(self, key: str):
        if not isinstance(key,str) or not key or key!=key.strip():
            raise ValueError('Invalid manifest Part key')
        self.conn.execute('INSERT OR IGNORE INTO parts VALUES(?)',(key,))

    def finish_processing(self, job_id: int, token: str, outputs: list[tuple]):
        """Atomically register verified outputs and mark process done. No I/O here."""
        if not outputs:
            raise ValueError('No verified outputs')
        with self.tx():
            job=self.conn.execute("SELECT * FROM jobs WHERE id=? AND token=? AND state='active' AND stage='process'",(job_id,token)).fetchone()
            if job is None:
                raise StateError('Stale processing claim')
            seen=set()
            for part_key,path,sha256 in outputs:
                if part_key in seen or len(sha256)!=64 or any(c not in '0123456789abcdef' for c in sha256) or not path:
                    raise ValueError('Duplicate Part or invalid artifact metadata')
                seen.add(part_key)
                self._part(part_key)
                self.conn.execute('INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES(?,?,?,?,?)',(part_key,job['chat_id'],job['message_id'],path,sha256))
            self.conn.execute("UPDATE jobs SET state='done',token=NULL WHERE id=?",(job_id,))

    def hold_job(self, job_id: int, token: str):
        with self.tx():
            if self.conn.execute("UPDATE jobs SET state='held',token=NULL WHERE id=? AND token=? AND state='active'",(job_id,token)).rowcount!=1:
                raise StateError('Stale job claim')

    def claim_publish(self, destination_id: int):
        with self.tx():
            if not self.conn.execute('SELECT 1 FROM destination WHERE chat_id=? AND complete=1',(destination_id,)).fetchone():
                raise StateError('Destination inventory gate closed')
            row=self.conn.execute('SELECT o.* FROM outputs o WHERE NOT EXISTS(SELECT 1 FROM publish p WHERE p.part_key=o.part_key) AND NOT EXISTS(SELECT 1 FROM receipts r WHERE r.destination_id=? AND r.part_key=o.part_key) ORDER BY o.id LIMIT 1',(destination_id,)).fetchone()
            if row is None:
                return None
            token=uuid.uuid4().hex
            self.conn.execute("INSERT INTO publish VALUES(?,?,?,'claimed',?,?)",(row['part_key'],destination_id,row['id'],token,time.time()))
            return dict(row,token=token,destination_id=destination_id)

    def confirm_publish(self, token: str, destination_id: int, message_id: int, verified_part: str):
        """Caller supplies remotely verified receipt; can reconcile ambiguous claim."""
        with self.tx():
            row=self.conn.execute('SELECT * FROM publish WHERE token=? AND destination_id=? AND part_key=?',(token,destination_id,verified_part)).fetchone()
            if row is None:
                raise StateError('Receipt does not match claim')
            other=self.conn.execute('SELECT 1 FROM receipts WHERE destination_id=? AND message_id=? AND part_key<>?',(destination_id,message_id,verified_part)).fetchone()
            if other:
                raise StateError('Remote message belongs to another Part')
            if row['state']=='posted':
                if not self.conn.execute('SELECT 1 FROM receipts WHERE destination_id=? AND message_id=? AND part_key=? AND origin=\'upload\'',(destination_id,message_id,verified_part)).fetchone():
                    raise StateError('Conflicting receipt')
                return
            self.conn.execute("INSERT INTO receipts VALUES(?,?,?,'upload')",(destination_id,message_id,verified_part))
            self.conn.execute("UPDATE publish SET state='posted',updated_at=? WHERE token=?",(time.time(),token))

    def recover_exclusive(self):
        """Only after all workers stopped. Do not replay uncertain sends."""
        with self.tx():
            self.conn.execute("UPDATE jobs SET state='queued',token=NULL WHERE state='active'")
            self.conn.execute("UPDATE publish SET state='ambiguous',updated_at=? WHERE state='claimed'",(time.time(),))
            self.conn.execute("UPDATE publish_attempts SET stage='ambiguous',reason='Interrupted before durable confirmation' WHERE stage IN ('preparing','sending')")
            self.conn.execute("UPDATE update_requests SET state='ambiguous',reason='Interrupted before durable confirmation' WHERE state IN ('preparing','sending')")
