"""One validated descriptor per send; no cross-task trust in file metadata."""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import stat
from .archive import sha256_file
from .filename_inventory_v2 import is_file_key, publication_filename

def identity(path):
    path=Path(path)
    s=path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_size<=0 or path.resolve(strict=True)!=path:
        raise ValueError("Unsafe prepared file")
    return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)

@dataclass(frozen=True)
class SourceMedia:
    chat_id:int
    message_id:int
    document_id:int
    name:str
    size:int

@dataclass(frozen=True)
class Prepared:
    path:Path
    key:str
    sha256:str
    fingerprint:tuple
    source:SourceMedia|None=None

    @property
    def size(self): return self.fingerprint[2]
    @property
    def filename(self): return publication_filename(self.key,self.path)
    def check_identity(self):
        if identity(self.path)!=self.fingerprint:
            raise ValueError("Prepared artifact changed")
    def check(self):
        # Metadata can be identical for same-size rewrites on coarse-clock
        # filesystems. Never use stat equality as content evidence.
        self.check_identity()
        if sha256_file(self.path)!=self.sha256:
            raise ValueError("Prepared artifact SHA-256 changed")
        self.check_identity()
    def caption(self,token):
        mode="Mode: original-edz" if is_file_key(self.key) else "Part: "+self.key
        result=f"EPLAN EDZ\n{mode}\nFile: {self.filename}\nSHA-256: {self.sha256}\nRequest: {token}"
        if len(result)>1024 or self.filename==".edz":
            raise ValueError("Invalid publication caption")
        return result

def source_media(db,row,path,size):
    """Only a direct, unchanged, non-generated single-Part download is eligible."""
    if is_file_key(row["part_key"]):
        return None
    r=db.conn.execute("""SELECT o.chat_id,o.message_id,f.name,f.size_bytes,d.document_id,d.durable_bytes,
        d.final_sha,j.path,v.generated,s.enabled FROM outputs o JOIN output_validation v ON v.output_id=o.id
        JOIN source_files f USING(chat_id,message_id) JOIN sources s USING(chat_id)
        JOIN jobs j ON j.chat_id=o.chat_id AND j.message_id=o.message_id AND j.stage='download' AND j.state='done'
        JOIN download_state d ON d.job_id=j.id
        WHERE o.id=? AND f.kind='edz' AND v.sha256=o.sha256""",(row["output_id"],)).fetchone()
    if (r is None or r["generated"] or not r["enabled"] or not r["document_id"]
        or r["final_sha"]!=row["sha256"] or r["size_bytes"]!=size or r["durable_bytes"]!=size
        or r["path"]!=str(path) or r["name"]!=publication_filename(row["part_key"],path)):
        return None
    return SourceMedia(r["chat_id"],r["message_id"],r["document_id"],r["name"],size)
