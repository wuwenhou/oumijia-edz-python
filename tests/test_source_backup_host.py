import asyncio
import datetime as dt

import pytest

from edzbot.control_v2 import Control
from edzbot.state_v2 import StateV2
from scripts.source_backup_host import audit_tree, BackupError, run_cycle

A="a"*40
B="b"*40
C="c"*40
NOW=dt.datetime(2026,12,2,tzinfo=dt.timezone.utc).timestamp()


@pytest.fixture
def db(tmp_path):
    s=StateV2(tmp_path/"state.sqlite3")
    yield s
    s.close()


def test_monthly_once_and_next_month(db):
    calls=[]
    def perform(sha):
        calls.append(sha)
        return B
    assert run_cycle(db.conn,A,perform,now=NOW)=="done"
    assert run_cycle(db.conn,A,perform,now=NOW+86400) is None
    assert run_cycle(db.conn,C,perform,now=NOW+31*86400)=="done"
    assert calls==[A,C]


def test_manual_replay_requires_admin(db):
    c=Control(db,chat_id=-1001,admins=[123],destination_id=-1002,resolver=None,clock=lambda:NOW)
    assert asyncio.run(c.handle(-1001,999,1,"/backup")) is None
    assert asyncio.run(c.handle(-1002,123,1,"/backup")) is None
    assert asyncio.run(c.handle(-1001,123,1,"/backup")).startswith("BACKUP_QUEUED")
    assert asyncio.run(c.handle(-1001,123,1,"/backup")).startswith("BACKUP_QUEUED")
    assert db.conn.execute("SELECT count(*) FROM source_backups").fetchone()[0]==1
    assert "queued" in asyncio.run(c.handle(-1001,123,2,"/backupstatus"))
    assert asyncio.run(c.handle(-1001,123,3,"/backup arbitrary-url")).startswith("REJECTED")


def test_manual_job_and_monthly_job(db):
    db.conn.execute("INSERT INTO source_backups(request_key,origin,requested_by,requested_at) VALUES('manual:1','manual',123,?)",(NOW-1,))
    assert run_cycle(db.conn,A,lambda _:B,now=NOW)=="done"
    assert run_cycle(db.conn,A,lambda _:B,now=NOW)=="done"
    assert run_cycle(db.conn,A,lambda _:B,now=NOW) is None
    assert db.conn.execute("SELECT count(*) FROM source_backups WHERE state='done'").fetchone()[0]==2


def test_retry_pins_original_deployed_commit(db):
    def fail(sha):
        assert sha==A
        raise ConnectionError("no network")
    assert run_cycle(db.conn,A,fail,now=NOW)=="queued"
    def recovered(sha):
        assert sha==A
        return B
    assert run_cycle(db.conn,C,recovered,now=NOW+300)=="done"
    row=db.conn.execute("SELECT source_commit,snapshot_commit,attempts FROM source_backups").fetchone()
    assert tuple(row)==(A,B,2)


def test_recover_running_request_without_repinning(db):
    db.conn.execute("""INSERT INTO source_backups(request_key,origin,state,source_commit,attempts,requested_at)
        VALUES('monthly:2026-12','monthly','running',?,1,?)""",(A,NOW))
    def resume(sha):
        assert sha==A
        return B
    assert run_cycle(db.conn,C,resume,now=NOW+300)=="done"
    assert db.conn.execute("SELECT state FROM source_backups").fetchone()[0]=="done"


def test_failures_bounded(db):
    def fail(_):
        raise ConnectionError("no network")
    for i in range(4):
        assert run_cycle(db.conn,A,fail,now=NOW+i*300)=="queued"
    assert run_cycle(db.conn,A,fail,now=NOW+1200)=="failed"
    assert run_cycle(db.conn,A,fail,now=NOW+1500) is None


def test_tree_audit_code_only():
    def tree(path,mode="100644",kind="blob"):
        return f"{mode} {kind} {A}\t{path}".encode()+b"\0"
    audit_tree(tree("edzbot/main.py")+tree(".env.example")+tree("docs/design.md"))
    for bad in ("data/state.sqlite3","edzbot/session.session","config/edz.env","edzbot/token.txt","work/a.edz","secrets/key.txt"):
        with pytest.raises(BackupError):
            audit_tree(tree(bad))
    with pytest.raises(BackupError):
        audit_tree(tree("edzbot/link.py","120000"))
