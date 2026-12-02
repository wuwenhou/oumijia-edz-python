"""Opaque EDZ document identities, distinct from manifest Part identities."""
from pathlib import Path
import re
from .name_guard import normalize_edz_name
from .archive import safe_basename
from .state_v2 import StateError

PREFIX="@edz-file:"
def file_key(name):
    if not isinstance(name,str) or not name.lower().endswith(".edz"):
        raise ValueError("Expected EDZ filename")
    return PREFIX+normalize_edz_name(safe_basename(name))

def is_file_key(key):
    return isinstance(key,str) and key.startswith(PREFIX)

def publication_filename(key,path):
    if is_file_key(key):
        return Path(path).name
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]',"_",key).strip(". ")[:180]+".edz"

def publication_name_key(key,path):
    return file_key(publication_filename(key,path))

def name_ready(db,dest):
    return db.conn.execute("SELECT 1 FROM filename_inventory WHERE destination_id=? AND complete=1",(dest,)).fetchone() is not None

def has_name(db,dest,key):
    return db.conn.execute("SELECT 1 FROM receipts WHERE destination_id=? AND part_key=?",(dest,key)).fetchone() is not None

def record_name(db,dest,mid,name):
    key=file_key(name)
    db._part(key)
    db.conn.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,'inventory')",(dest,mid,key))
    return key

async def index_filenames(db,reader,dest,on_progress=None):
    """Metadata-only, 100-message atomic checkpoints; no document downloads.
    Caller keeps publishers stopped until the first catch-up finishes.
    """
    with db.tx():
        db.conn.execute("INSERT OR IGNORE INTO filename_inventory(destination_id) VALUES(?)",(dest,))
        db.conn.execute("UPDATE filename_inventory SET complete=0 WHERE destination_id=?",(dest,))
    cursor=db.conn.execute("SELECT cursor FROM filename_inventory WHERE destination_id=?",(dest,)).fetchone()[0]
    latest=await reader.get_messages(dest,limit=1)
    snapshot=latest[0].id if latest else 0
    if snapshot<cursor:
        raise StateError("Filename inventory history regressed")
    page=[]
    def commit():
        nonlocal cursor
        if not page: return
        with db.tx():
            for mid,name,missing in page:
                if name is not None:
                    record_name(db,dest,mid,name)
                    if missing:
                        db.conn.execute("INSERT OR IGNORE INTO caption_fill_queue(destination_id,message_id) VALUES(?,?)",(dest,mid))
            cursor=page[-1][0]
            db.conn.execute("UPDATE filename_inventory SET cursor=? WHERE destination_id=?",(cursor,dest))
        page.clear()
        if on_progress: on_progress(cursor,snapshot)
    if cursor<snapshot:
        async for msg in reader.iter_messages(dest,min_id=cursor,max_id=snapshot+1,reverse=True):
            name=getattr(getattr(msg,"file",None),"name",None)
            if not getattr(msg,"document",None) or not isinstance(name,str) or not name.lower().endswith(".edz"):
                name=None
            else:
                # Validate the basename without opening the file.
                file_key(name)
            page.append((msg.id,name,bool(name and not (getattr(msg,'raw_text',None) or '').strip())))
            if len(page)>=100: commit()
        commit()
    latest=await reader.get_messages(dest,limit=1)
    high=latest[0].id if latest else 0
    if high<snapshot:
        raise StateError("Filename inventory history regressed")
    with db.tx():
        db.conn.execute("UPDATE filename_inventory SET cursor=?,complete=? WHERE destination_id=?",(snapshot,int(high==snapshot),dest))
    return high==snapshot
