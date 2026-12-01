"""Plan multipart groups using 7z start-header CRC and exact advertised length."""
import struct
import zlib
from collections import defaultdict
from .download_manager import VOLUME, MAX_GROUP

def archive_length(header):
    if len(header)<32 or header[:6]!=b"7z\xbc\xaf\x27\x1c":
        raise ValueError("Missing 7z signature")
    crc,offset,size=struct.unpack_from("<IQQ",header,8)
    if zlib.crc32(header[12:32])!=crc or size<=0:
        raise ValueError("Invalid 7z start header")
    return 32+offset+size

async def plan_observed(db,manager,reader,seen):
    groups=defaultdict(list)
    for row in db.conn.execute("""SELECT f.* FROM source_files f JOIN sources s USING(chat_id)
        JOIN source_scan_status ss USING(chat_id) WHERE f.kind='volume' AND s.enabled=1 AND ss.initial_complete=1"""):
        m=VOLUME.fullmatch(row["name"])
        if m:
            groups[(row["chat_id"],m.group(1).casefold())].append((int(m.group(2)),row))
    for (chat,key),rows in groups.items():
        rows.sort(key=lambda x:x[0])
        fingerprint=(chat,key,tuple((i,r["message_id"],r["size_bytes"]) for i,r in rows))
        if fingerprint in seen or db.conn.execute("SELECT 1 FROM volume_plan WHERE chat_id=? AND group_name=?",(chat,key)).fetchone():
            continue
        total=sum(r["size_bytes"] for i,r in rows)
        if [i for i,r in rows]!=list(range(1,len(rows)+1)) or not 32<=total<=MAX_GROUP:
            seen.add(fingerprint)
            continue
        first=rows[0][1]
        remote=await reader.inspect(chat,first["message_id"])
        if remote.size_bytes!=first["size_bytes"] or remote.name!=first["name"]:
            seen.add(fingerprint)
            continue
        stream=reader.chunks(chat,first["message_id"],remote.document_id,0)
        try:
            header=await anext(stream)
        finally:
            await stream.aclose()
        try:
            length=archive_length(header)
        except ValueError:
            seen.add(fingerprint)
            continue
        if length==total:
            manager.plan_volumes(chat,key,len(rows))
        seen.add(fingerprint)
