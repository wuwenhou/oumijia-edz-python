from pathlib import Path
from types import SimpleNamespace
import asyncio
from edzbot.filename_inventory_v2 import file_key,index_filenames,name_ready
from edzbot.state_v2 import StateV2
from edzbot.caption_inventory_v2 import CaptionInventoryVerifier

def test_name_index_metadata_only(tmp_path):
    db=StateV2(tmp_path/"s.sqlite")
    db.bind_destination(-200)
    msg=SimpleNamespace(id=1,document=object(),file=SimpleNamespace(name="A.EDZ"))
    class Reader:
        async def get_messages(self,chat,**kw): return [msg]
        async def iter_messages(self,chat,**kw): yield msg
    assert asyncio.run(index_filenames(db,Reader(),-200))
    assert name_ready(db,-200)
    assert db.conn.execute("SELECT part_key FROM receipts").fetchone()[0]==file_key("a.edz")
    db.close()

def test_original_caption_identity():
    m=SimpleNamespace(chat_id=-200,file=SimpleNamespace(name="A.edz"),
        raw_text="EPLAN EDZ\nMode: original-edz\nFile: A.edz\nSHA-256: "+"a"*64)
    assert asyncio.run(CaptionInventoryVerifier(-200)(m))==(file_key("a.edz"),)
