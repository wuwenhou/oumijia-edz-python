from pathlib import Path
from edzbot.state_v2 import StateV2
from edzbot.filename_inventory_v2 import file_key, publication_filename, publication_name_key

def test_name_policy(tmp_path):
    db=StateV2(tmp_path/"state.sqlite3")
    assert file_key("SIE.A.EDZ")==file_key("sie.a.edz")
    assert publication_name_key("SIE.A","/tmp/part.edz")==file_key("SIE.A.edz")
    assert publication_name_key(file_key("A.edz"),"/tmp/A.edz")==file_key("a.edz")
    assert db.conn.execute("SELECT edz_name_key(?,?)",("SIE.A","/tmp/part.edz")).fetchone()[0]==file_key("SIE.A.edz")
    assert db.conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    db.close()
