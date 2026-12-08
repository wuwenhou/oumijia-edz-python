"""Read-only, bounded download lists for the authorized Telegram control UI."""
from __future__ import annotations

import math

PAGE_SIZE = 10
LABELS = {"queued": "Chờ tải", "active": "Đang tải",
          "done": "Đã tải (lịch sử)", "held": "Giữ kiểm tra"}


def safe_name(value):
    return "".join(c if c.isprintable() else " " for c in str(value or ""))[:105]


def mib(value):
    return f"{value/1048576:.1f} MiB"


def download_page(conn, state, page=1, *, page_size=PAGE_SIZE):
    if state not in LABELS or type(page) is not int or not 1 <= page <= 1000000:
        raise ValueError("Invalid download list")
    if type(page_size) is not int or not 1 <= page_size <= PAGE_SIZE:
        raise ValueError("Invalid page size")
    total = conn.execute("SELECT count(*) FROM jobs WHERE stage='download' AND state=?",
                         (state,)).fetchone()[0]
    pages = max(1, math.ceil(total/page_size))
    page = min(page, pages)
    order = {"queued": "f.size_bytes,j.id", "active": "j.id",
             "done": "j.id DESC", "held": "j.id"}[state]
    rows = conn.execute("""SELECT j.id,f.name,f.size_bytes,COALESCE(d.durable_bytes,0),
            COALESCE(s.enabled,0),COALESCE(c.state,'')
        FROM jobs j JOIN source_files f USING(chat_id,message_id)
        JOIN sources s USING(chat_id)
        LEFT JOIN download_state d ON d.job_id=j.id
        LEFT JOIN cleanup_journal c ON c.path=j.path
        WHERE j.stage='download' AND j.state=?
        ORDER BY """+order+" LIMIT ? OFFSET ?", (state,page_size,(page-1)*page_size)).fetchall()
    lines = [f"📥 {LABELS[state]} — {total} file | Trang {page}/{pages}"]
    if state == "queued":
        lines.append("Xếp theo dung lượng; thứ tự tải thực tế còn phụ thuộc ưu tiên hãng, nguồn, volume và SSD.")
    if state == "done":
        lines.append("Hoàn tất tải theo SQLite, không đồng nghĩa file còn trên SSD.")
    for job,name,size,durable,enabled,cleanup in rows:
        line=f"#{job} {safe_name(name)} | {mib(size)}"
        if state in ("active","queued"):
            line+=f" | {min(100,100*durable/size):.1f}%"
        if not enabled:
            line+=" | Nguồn tắt"
        if state=="done":
            line+=" | Đã dọn" if cleanup=="cleaned" else " | Chưa ghi dọn"
        lines.append(line)
    if not rows:
        lines.append("Không có file.")
    return "\n".join(lines), page, pages


def overview_preview(conn):
    return "\n\n".join(download_page(conn,state,1,page_size=3)[0]
                         for state in ("active","queued","done"))
