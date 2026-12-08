"""RC24 positive send acknowledgements; never represent these as remote hashes."""
from dataclasses import dataclass
from .state_v2 import StateError
from .filename_inventory_v2 import publication_name_key, record_name

@dataclass(frozen=True)
class SendAck:
    destination_id: int
    message_id: int
    filename: str
    size_bytes: int
    caption: str

def initialize(db):
    # Additive table, no user_version bump: older runtime can open the same DB.
    with db.tx():
        db.conn.execute("""CREATE TABLE IF NOT EXISTS publish_ack_v24(
            token TEXT PRIMARY KEY REFERENCES publish_attempts(token),
            destination_id INTEGER NOT NULL REFERENCES destination(chat_id),
            message_id INTEGER NOT NULL CHECK(message_id>0),
            output_id INTEGER NOT NULL REFERENCES outputs(id),
            part_key TEXT NOT NULL REFERENCES parts(part_key),
            name_key TEXT NOT NULL REFERENCES parts(part_key),
            local_sha256 TEXT NOT NULL CHECK(length(local_sha256)=64),
            size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
            filename TEXT NOT NULL, ack_at REAL NOT NULL,
            UNIQUE(destination_id,message_id),
            FOREIGN KEY(destination_id,message_id,part_key)
                REFERENCES receipts(destination_id,message_id,part_key))""")
        db.conn.execute("CREATE INDEX IF NOT EXISTS publish_ack_v24_name ON publish_ack_v24(destination_id,name_key)")
        db.conn.execute("CREATE INDEX IF NOT EXISTS publish_ack_v24_time ON publish_ack_v24(ack_at)")

def commit_ack(publisher, token, prepared, ack):
    """Caller holds a DB transaction. All evidence and Posted commit together."""
    p=publisher
    db=p.db
    if not db.conn.in_transaction or not p.filename_only or p.ack_queue is None:
        raise StateError("ACK commit requires filename-only reservation transaction")
    row=p._get(token)
    if (not isinstance(ack,SendAck) or type(ack.message_id) is not int or ack.message_id<=0
        or type(ack.destination_id) is not int or ack.destination_id!=p.dest
        or type(ack.size_bytes) is not int or ack.size_bytes!=prepared.size
        or ack.filename!=prepared.filename or ack.caption!=prepared.caption(token)
        or row["part_key"]!=prepared.key or row["sha256"]!=prepared.sha256
        or row["path"]!=str(prepared.path) or row["state"]!="claimed"
        or row["stage"]!="sending" or row["candidate_message_id"] is not None):
        raise StateError("Positive send ACK mismatch")
    prepared.check_identity()
    q=db.conn.execute("SELECT size_bytes,ack_at FROM publisher_v4_queue WHERE token=?",(token,)).fetchone()
    if q is None or q[0]!=ack.size_bytes or q[1] is not None:
        raise StateError("ACK reservation mismatch")
    if db.conn.execute("SELECT 1 FROM receipts WHERE destination_id=? AND message_id=?",
                       (p.dest,ack.message_id)).fetchone():
        raise StateError("Remote message already recorded")
    name=publication_name_key(row["part_key"],row["path"])
    if db.conn.execute("SELECT 1 FROM receipts WHERE destination_id=? AND part_key=?",(p.dest,name)).fetchone():
        raise StateError("Name became occupied during send")
    now=p.clock()
    db.conn.execute("INSERT INTO receipts VALUES(?,?,?,'upload')",(p.dest,ack.message_id,row["part_key"]))
    record_name(db,p.dest,ack.message_id,ack.filename)
    # Alias is an ACK-backed upload, not independent historical inventory.
    db.conn.execute("UPDATE receipts SET origin='upload' WHERE destination_id=? AND message_id=? AND part_key=?",
                    (p.dest,ack.message_id,name))
    db.conn.execute("INSERT INTO publish_ack_v24 VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (token,p.dest,ack.message_id,row["output_id"],row["part_key"],name,
                     row["sha256"],ack.size_bytes,ack.filename,now))
    if db.conn.execute("UPDATE publish SET state='posted',updated_at=? WHERE token=? AND state='claimed'",(now,token)).rowcount!=1:
        raise StateError("Lost publication claim")
    if db.conn.execute("UPDATE publish_attempts SET stage='posted',candidate_message_id=?,reason=NULL WHERE token=? AND stage='sending'",(ack.message_id,token)).rowcount!=1:
        raise StateError("Lost send attempt")
    if db.conn.execute("DELETE FROM publisher_v4_queue WHERE token=?",(token,)).rowcount!=1:
        raise StateError("Lost reservation")

def has_ack_receipt(db,destination,key):
    if not db.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publish_ack_v24'").fetchone():
        return False
    return db.conn.execute("""SELECT 1 FROM publish_ack_v24 k
        JOIN publish p ON p.token=k.token AND p.output_id=k.output_id AND p.part_key=k.part_key
        JOIN publish_attempts a ON a.token=p.token
        JOIN outputs o ON o.id=k.output_id AND o.part_key=k.part_key
        JOIN receipts r ON r.destination_id=k.destination_id AND r.message_id=k.message_id
             AND r.part_key=? AND r.origin='upload'
        WHERE k.destination_id=? AND p.destination_id=k.destination_id
          AND (k.part_key=? OR k.name_key=?)
          AND k.name_key=edz_name_key(o.part_key,o.path)
          AND p.state='posted' AND a.stage='posted' AND a.candidate_message_id=k.message_id
          AND o.sha256=k.local_sha256 AND k.size_bytes>0 LIMIT 1""",(key,destination,key,key)).fetchone() is not None

def stats(db,now):
    return db.conn.execute("SELECT count(*),COALESCE(sum(size_bytes),0) FROM publish_ack_v24 WHERE ack_at>=?",(now-3600,)).fetchone()
