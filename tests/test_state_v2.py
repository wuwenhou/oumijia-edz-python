from concurrent.futures import ThreadPoolExecutor
import sqlite3
import pytest
from edzbot.state_v2 import StateV2, StateError, MIGRATIONS

@pytest.fixture
def db(tmp_path):
    s=StateV2(tmp_path/'state-v2.sqlite3')
    yield s
    s.close()


def populate(s, chat=-1001, mid=1, part='ABC.1'):
    s.add_source(chat)
    s.scan_batch(chat,[(mid,'a.edz','edz',10)],mid)
    j=s.claim_job('download'); s.finish_job(j['id'],j['token'],'/test/a')
    s.queue_process(chat,mid)
    j=s.claim_job('process'); s.finish_processing(j['id'],j['token'],[(part,'/test/output','a'*64)])


def test_schema(db):
    assert db.conn.execute('PRAGMA user_version').fetchone()[0]==14
    assert db.conn.execute('PRAGMA journal_mode').fetchone()[0]=='wal'
    assert db.conn.execute('PRAGMA foreign_keys').fetchone()[0]==1


def test_migrate_v1(tmp_path):
    p=tmp_path/'v1.sqlite'; c=sqlite3.connect(p)
    for sql in MIGRATIONS[0]: c.execute(sql)
    c.execute('PRAGMA user_version=1'); c.execute('INSERT INTO sources(chat_id) VALUES(-1001)'); c.commit(); c.close()
    s=StateV2(p)
    assert s.conn.execute('SELECT chat_id FROM sources').fetchone()[0]==-1001
    assert s.conn.execute('PRAGMA user_version').fetchone()[0]==14
    s.close()


def test_legacy_refused(tmp_path):
    p=tmp_path/'legacy.sqlite'; c=sqlite3.connect(p); c.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY)'); c.close()
    with pytest.raises(StateError): StateV2(p)
    with sqlite3.connect(p) as c: assert c.execute('PRAGMA user_version').fetchone()[0]==0


def test_sources_and_checkpoint(db):
    for c in (-1001,-1002):
        db.add_source(c); db.scan_batch(c,[(1,'a.edz','edz',1)],1); db.scan_batch(c,[(1,'a.edz','edz',1)],1)
    assert db.conn.execute('SELECT count(*) FROM source_files').fetchone()[0]==2
    with pytest.raises(StateError): db.scan_batch(-1001,[(2,'b.edz','edz',1),(4,'c.edz','edz',1)],3)
    assert db.conn.execute('SELECT count(*) FROM source_files').fetchone()[0]==2
    with pytest.raises(StateError): db.scan_batch(-1001,[],0)


def test_download_order_cap_recovery(db):
    db.add_source(-1001); db.scan_batch(-1001,[(1,'a.edz','edz',8),(2,'b.edz','edz',3),(3,'c.edz','edz',5),(4,'d.edz','edz',6),(5,'e.edz','edz',151*1024**3)],5)
    claims=[db.claim_job('download') for _ in range(3)]
    assert [j['message_id'] for j in claims]==[2,3,4]
    assert db.claim_job('download') is None
    db.recover_exclusive()
    with pytest.raises(StateError): db.finish_job(claims[0]['id'],claims[0]['token'],'/x')
    assert db.claim_job('download')['message_id']==2


def test_multipart_fail_closed(db):
    db.add_source(-1001); db.scan_batch(-1001,[(1,'a.7z.001','volume',20)],1)
    j=db.claim_job('download'); db.finish_job(j['id'],j['token'],'/x')
    with pytest.raises(StateError): db.queue_process(-1001,1)


def test_inventory_and_part_dedup(db):
    populate(db); populate(db,-1002,1,'ABC.1'); db.bind_destination(-2001)
    with pytest.raises(StateError): db.claim_publish(-2001)
    db.inventory_record(-2001,5,[],unresolved='bad manifest')
    with pytest.raises(StateError): db.complete_inventory(-2001,5,full_scan_verified=True)
    db.inventory_record(-2001,5,['ABC.1'])
    with pytest.raises(StateError): db.complete_inventory(-2001,5)
    db.complete_inventory(-2001,5,full_scan_verified=True)
    assert db.claim_publish(-2001) is None


def test_two_publishers_and_ambiguous(db,tmp_path):
    populate(db); populate(db,-1002,1,'ABC.1'); db.bind_destination(-2001); db.complete_inventory(-2001,0,full_scan_verified=True)
    def claim(_):
        s=StateV2(tmp_path/'state-v2.sqlite3')
        try: return s.claim_publish(-2001)
        finally: s.close()
    with ThreadPoolExecutor(max_workers=2) as pool: claims=list(pool.map(claim,range(2)))
    assert sum(c is not None for c in claims)==1
    c=next(c for c in claims if c)
    db.recover_exclusive(); assert db.claim_publish(-2001) is None
    with pytest.raises(StateError): db.confirm_publish(c['token'],-2001,8,'WRONG')
    db.confirm_publish(c['token'],-2001,8,'ABC.1'); db.confirm_publish(c['token'],-2001,8,'ABC.1')
    with pytest.raises(StateError): db.confirm_publish(c['token'],-2001,9,'ABC.1')
    assert db.conn.execute('SELECT state FROM publish').fetchone()[0]=='posted'


def test_atomic_processing(db):
    db.add_source(-1001); db.scan_batch(-1001,[(1,'a.edz','edz',1)],1)
    j=db.claim_job('download'); db.finish_job(j['id'],j['token'],'/x')
    db.queue_process(-1001,1); j=db.claim_job('process')
    with pytest.raises(ValueError): db.finish_processing(j['id'],j['token'],[('P1','/x','a'*64),('P2','/y','bad')])
    assert db.conn.execute('SELECT count(*) FROM outputs').fetchone()[0]==0
    assert db.conn.execute('SELECT state FROM jobs WHERE id=?',(j['id'],)).fetchone()[0]=='active'
    db.finish_processing(j['id'],j['token'],[('P1','/x','a'*64),('P2','/y','b'*64)])
    assert db.conn.execute('SELECT count(*) FROM outputs').fetchone()[0]==2
    with pytest.raises(StateError): db.finish_processing(j['id'],j['token'],[('P1','/x','a'*64)])


def test_source_destination_disjoint(db):
    db.add_source(-1001)
    with pytest.raises(StateError): db.bind_destination(-1001)
    db.bind_destination(-2001)
    with pytest.raises(StateError): db.add_source(-2001)


@pytest.mark.parametrize("old_version",[11,12])
def test_four_publisher_migration_preserves_uncertain_attempts(tmp_path,old_version):
    p=tmp_path/"old.sqlite"
    with sqlite3.connect(p) as c:
        c.execute("PRAGMA foreign_keys=ON")
        for migration in MIGRATIONS[:old_version]:
            for sql in migration:
                c.execute(sql)
        c.execute(f"PRAGMA user_version={old_version}")
        c.execute("INSERT INTO sources(chat_id) VALUES(-1001)")
        c.execute("INSERT INTO source_files VALUES(-1001,1,'a.edz','edz',1)")
        c.execute("INSERT INTO destination(chat_id) VALUES(-2001)")
        c.execute("INSERT INTO parts VALUES('P1')")
        c.execute("INSERT INTO outputs VALUES(1,'P1',-1001,1,'/test/a',?)",("a"*64,))
        c.execute("INSERT INTO publisher_accounts VALUES(1,101)")
        c.execute("INSERT INTO publisher_accounts VALUES(2,102)")
        c.execute("INSERT INTO publish VALUES('P1',-2001,1,'ambiguous','oldtoken',1)")
        c.execute("INSERT INTO publish_attempts VALUES('oldtoken',1,'ambiguous',99,'lost ack',1)")
        c.execute("INSERT INTO update_requests(id,chat_id,message_id,part_key,requested_by,state,slot,created_at) VALUES(1,-1001,1,'P1',99,'ambiguous',2,1)")
        c.execute("UPDATE publish_policy SET enabled=1")
    db=StateV2(p)
    try:
        assert db.conn.execute("PRAGMA user_version").fetchone()[0]==14
        assert not db.conn.execute("PRAGMA foreign_key_check").fetchall()
        assert tuple(db.conn.execute("SELECT slot,stage,candidate_message_id FROM publish_attempts").fetchone())==(1,"ambiguous",99)
        assert tuple(db.conn.execute("SELECT slot,state FROM update_requests").fetchone())==(2,"ambiguous")
        assert db.conn.execute("SELECT enabled FROM publish_policy").fetchone()[0]==0
        assert db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]==1
        db.conn.execute("INSERT INTO publisher_accounts VALUES(3,103)")
        db.conn.execute("INSERT INTO publisher_accounts VALUES(4,104)")
        assert db.conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        with pytest.raises(sqlite3.IntegrityError):
            db.conn.execute("INSERT INTO publisher_accounts VALUES(5,105)")
    finally:
        db.close()
