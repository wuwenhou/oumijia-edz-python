"""Optional SQLite cache of positively matched remote prefix ranges.
Not a receipt. Never changes send, cleanup, or wait state. Bound to token,
destination, message, immutable document identity, caption, local SHA and size.
One row per active token, no media stored. Database errors degrade to no cache.
"""
import hashlib
import json
import logging
import sqlite3

log=logging.getLogger(__name__)

class ProofCheckpoints:
    def __init__(self,db):
        self.db=db
        with db.tx():
            db.conn.execute("""CREATE TABLE IF NOT EXISTS publisher_v12_prefix(
                token TEXT PRIMARY KEY REFERENCES publish_attempts(token) ON DELETE CASCADE,
                binding TEXT NOT NULL,
                covered INTEGER NOT NULL CHECK(covered>0),
                digest TEXT NOT NULL,
                fingerprint TEXT NOT NULL)""")
            db.conn.execute("""DELETE FROM publisher_v12_prefix WHERE token IN
                (SELECT token FROM publish_attempts WHERE stage='posted')""")

    def bind(self,token,destination,message,document,caption,filename,sha,size,path):
        identity=json.dumps([destination,message,document.id,document.access_hash,
            caption,filename,sha,size,str(path)],ensure_ascii=False,separators=(",",":"))
        return Prefix(self.db,token,hashlib.sha256(identity.encode()).hexdigest())

class Prefix:
    def __init__(self,db,token,binding):
        self.db,self.token,self.binding=db,token,binding
    def load(self):
        try:
            row=self.db.conn.execute("""SELECT covered,digest,fingerprint FROM publisher_v12_prefix
                WHERE token=? AND binding=?""",(self.token,self.binding)).fetchone()
            if row is not None:
                return row[0],row[1],tuple(json.loads(row[2]))
        except (sqlite3.Error,ValueError,TypeError):
            log.warning("HASH_PROOF_CACHE_READ_FAILED")
        return None
    def save(self,covered,digest,fp):
        try:
            with self.db.tx():
                self.db.conn.execute("""INSERT INTO publisher_v12_prefix VALUES(?,?,?,?,?)
                    ON CONFLICT(token) DO UPDATE SET binding=excluded.binding,
                    covered=excluded.covered,digest=excluded.digest,fingerprint=excluded.fingerprint""",
                    (self.token,self.binding,covered,digest,json.dumps(fp)))
        except sqlite3.Error:
            log.warning("HASH_PROOF_CACHE_WRITE_FAILED")
    def clear(self):
        try:
            with self.db.tx():
                self.db.conn.execute("DELETE FROM publisher_v12_prefix WHERE token=?",(self.token,))
        except sqlite3.Error:
            log.warning("HASH_PROOF_CACHE_CLEAR_FAILED")
