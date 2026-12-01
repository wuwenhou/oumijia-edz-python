import asyncio
from types import SimpleNamespace
import pytest

from edzbot.source_scanner import SourceScanner, ScanCooldown
from edzbot.state_v2 import StateV2, StateError


class Message:
    def __init__(self, mid, name=None, size=100):
        self.id = mid
        self.document = SimpleNamespace(size=size) if name else None
        self.file = SimpleNamespace(name=name)

    @property
    def text(self):
        raise AssertionError('Text must never be accessed')

    message = raw_text = caption = text


class FloodWaitError(Exception):
    seconds = 120


class FakeTelegram:
    def __init__(self, histories):
        self.histories = histories
        self.fail_at = None
        self.failure = ConnectionError
        self.calls = []
        self.append_after_snapshot = None

    async def get_messages(self, chat, *, limit):
        self.calls.append(('latest', chat))
        items = self.histories[chat][-limit:]
        if self.append_after_snapshot:
            self.histories[chat].append(self.append_after_snapshot)
            self.append_after_snapshot = None
        return items

    async def iter_messages(self, chat, *, min_id, max_id, reverse):
        assert reverse
        self.calls.append(('scan', chat, min_id, max_id))
        for msg in self.histories[chat]:
            if min_id < msg.id < max_id:
                if msg.id == self.fail_at:
                    raise self.failure()
                yield msg


@pytest.fixture
def db(tmp_path):
    state = StateV2(tmp_path / 'state.sqlite3')
    state.add_source(-101)
    state.add_source(-102)
    yield state
    state.close()


def checkpoint(db, chat=-101):
    return db.conn.execute('SELECT checkpoint FROM sources WHERE chat_id=?', (chat,)).fetchone()[0]


def status(db, chat=-101):
    return db.conn.execute('SELECT * FROM source_scan_status WHERE chat_id=?', (chat,)).fetchone()


def test_file_only_and_two_sources(db):
    client = FakeTelegram({-101: [Message(1), Message(2,'a.EDZ'), Message(3,'ignore.pdf'), Message(4,'a.7z'), Message(5,'a.7z.001')], -102: [Message(2,'b.edz')]})
    scanner = SourceScanner(db, client, page_size=2)
    a = asyncio.run(scanner.scan(-101))
    b = asyncio.run(scanner.scan(-102))
    assert (a.scanned, a.files, b.files) == (5,3,1)
    assert checkpoint(db)==5 and checkpoint(db,-102)==2
    assert status(db)['initial_complete']==1
    assert db.conn.execute('SELECT count(*) FROM source_files').fetchone()[0]==4
    assert [r[0] for r in db.conn.execute('SELECT kind FROM source_files WHERE chat_id=-101 ORDER BY message_id')]==['edz','7z','volume']
    asyncio.run(scanner.scan(-101))
    assert db.conn.execute('SELECT count(*) FROM jobs').fetchone()[0]==4


def test_crash_resume_snapshot(db):
    client = FakeTelegram({-101: [Message(i,f'{i}.edz') for i in range(1,7)]})
    scanner = SourceScanner(db,client,page_size=2)
    client.fail_at=4
    with pytest.raises(ConnectionError): asyncio.run(scanner.scan(-101))
    assert checkpoint(db)==2 and status(db)['snapshot_id']==6
    assert status(db)['initial_complete']==0
    assert status(db)['last_error']=='ConnectionError'
    client.fail_at=None
    client.histories[-101].append(Message(7,'new.edz'))
    resumed=SourceScanner(db,client,page_size=2)
    asyncio.run(resumed.scan(-101))
    assert checkpoint(db)==6 and status(db)['initial_complete']==1
    asyncio.run(resumed.scan(-101))
    assert checkpoint(db)==7
    assert db.conn.execute('SELECT count(*) FROM source_files').fetchone()[0]==7


def test_new_message_outside_snapshot(db):
    client=FakeTelegram({-101:[Message(1,'a.edz')]})
    client.append_after_snapshot=Message(2,'b.edz')
    scanner=SourceScanner(db,client)
    scanner.notify()
    assert checkpoint(db)==0
    asyncio.run(scanner.scan(-101))
    assert checkpoint(db)==1
    asyncio.run(scanner.scan(-101))
    assert checkpoint(db)==2


def test_floodwait_persists(db):
    now=[1000.0]
    client=FakeTelegram({-101:[Message(1,'a.edz')],-102:[Message(2,'b.edz')]})
    client.fail_at=1; client.failure=FloodWaitError
    scanner=SourceScanner(db,client,clock=lambda:now[0])
    with pytest.raises(FloodWaitError): asyncio.run(scanner.scan(-101))
    assert checkpoint(db)==0
    restarted=SourceScanner(db,client,clock=lambda:now[0])
    calls=len(client.calls)
    with pytest.raises(ScanCooldown): asyncio.run(restarted.scan(-102))
    assert len(client.calls)==calls
    now[0]=1120; client.fail_at=None
    asyncio.run(restarted.scan(-101))
    assert checkpoint(db)==1


def test_invalid_metadata_fail_closed(db):
    client=FakeTelegram({-101:[Message(1,'../bad.edz'), Message(2,'ok.edz')]})
    scanner=SourceScanner(db,client)
    with pytest.raises(StateError): asyncio.run(scanner.scan(-101))
    assert checkpoint(db)==0 and status(db)['initial_complete']==0


def test_empty_and_non_file_history(db):
    client=FakeTelegram({-101:[], -102:[Message(6),Message(20,'x.zip')]})
    scanner=SourceScanner(db,client)
    asyncio.run(scanner.scan(-101)); asyncio.run(scanner.scan(-102))
    assert checkpoint(db)==0 and checkpoint(db,-102)==20
    assert status(db)['initial_complete']==status(db,-102)['initial_complete']==1
    assert db.conn.execute('SELECT count(*) FROM jobs').fetchone()[0]==0


def test_disabled_source(db):
    db.conn.execute('UPDATE sources SET enabled=0 WHERE chat_id=-101')
    client=FakeTelegram({-101:[Message(1,'a.edz')]})
    with pytest.raises(StateError): asyncio.run(SourceScanner(db,client).scan(-101))
    assert not client.calls


def test_out_of_order_fail_closed(db):
    class OutOfOrder(FakeTelegram):
        async def iter_messages(self,*args,**kwargs):
            yield Message(2,'b.edz')
            yield Message(1,'a.edz')
    client=OutOfOrder({-101:[Message(2,'b.edz')]})
    with pytest.raises(StateError): asyncio.run(SourceScanner(db,client).scan(-101))
    assert checkpoint(db)==0 and status(db)['initial_complete']==0


def test_protected_message_does_not_block_eligible_files(db):
    protected=Message(2,'protected.edz')
    protected.noforwards=True
    client=FakeTelegram({-101:[Message(1,'a.edz'),protected,Message(3,'b.edz')]})
    result=asyncio.run(SourceScanner(db,client).scan(-101))
    assert (result.scanned,result.files)==(3,2)
    assert checkpoint(db)==3
    assert [r[0] for r in db.conn.execute("SELECT name FROM source_files ORDER BY message_id")]==['a.edz','b.edz']
