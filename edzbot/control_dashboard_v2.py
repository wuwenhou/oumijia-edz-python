"""Vietnamese Telegram Control Center. Read-only screens and confirmed actions.

No network access in dashboard queries. The existing Control dispatcher remains
the sole authority for state changes. Never show tokens, session contents or
arbitrary exception bodies. No historical EDZ scan or automatic resend.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import shutil
import time
from pathlib import Path

from .filename_inventory_v2 import name_ready
from .limits_v2 import GIB, MAX_GROUP, RESERVE, PROCESS_HEADROOM
from .publisher_v2 import PublishHeld
from .download_lists_v24 import download_page, overview_preview, LABELS

TZ=dt.timezone(dt.timedelta(hours=7))
STATES={"queued":"Chờ","active":"Đang chạy","done":"Hoàn thành","held":"Giữ kiểm tra",
        "posted":"Đã đăng","ambiguous":"Chưa xác nhận","claimed":"Đã nhận",
        "preparing":"Chuẩn bị","sending":"Đang gửi","failed":"Lỗi","running":"Đang chạy"}
PAGES={
    "home":"📊 Tổng quan","system":"🖥 Hệ thống","downloads":"📥 Tải xuống",
    "processing":"⚙️ Xử lý EDZ","publish":"📤 Đăng file","bots":"🤖 Quản lý Bot",
    "sources":"📂 Nguồn dữ liệu","queue":"📋 Hàng đợi","storage":"💾 Lưu trữ",
    "database":"🗄 Database","errors":"⚠️ Lỗi","reports":"📈 Báo cáo",
    "actions":"⏯ Điều khiển","settings":"⚙️ Cài đặt","help":"❔ Hướng dẫn",
    "backups":"🛡 Sao lưu",
}
ACTIONS={"pause":("⏸ Tạm dừng toàn bộ","/pause"),"resume":("▶ Tiếp tục","/resume"),
    "pause_upload":("⏸ Dừng đăng","/pause_upload"),"resume_upload":("▶ Bật đăng","/resume_upload"),
    "scan":("🔎 Quét nguồn","/scan"),"backup":("💾 Yêu cầu sao lưu mã nguồn","/backup")}
COMMANDS={"/start":"home","/menu":"home","/status":"home","/help":"help",
    "/server":"system","/health":"system","/cpu":"system","/ram":"system","/uptime":"system",
    "/disk":"storage","/speed":"settings","/downloads":"downloads","/publishers":"bots",
    "/sources":"sources","/queue":"queue","/errors":"errors","/backupstatus":"backups",
    "/processing":"processing","/reports":"reports","/database":"database"}

def fmt(n): return f"{int(n):,}".replace(",",".")
def gib(n): return f"{n/GIB:.2f} GiB"
def stamp(t): return dt.datetime.fromtimestamp(t,TZ).strftime("%d/%m/%Y %H:%M:%S")
def duration(sec):
    n=max(0,int(sec))
    return f"{n//86400} ngày {n%86400//3600:02d}:{n%3600//60:02d}:{n%60:02d}"
def short(s,n=100):
    return "".join(c if c.isprintable() else " " for c in str(s or ""))[:n]
def btn(label,data): return {"text":label,"callback_data":"edz:"+data}

class Dashboard:
    def __init__(self,control,data,*,started_at=None,send_interval=12,structural_auto=True,clock=time.time,rate_policy=None):
        self.control=control
        self.db=control.db.conn
        self.dest=control.dest
        self.data=Path(data)
        self.clock=clock
        self.started_at=clock() if started_at is None else started_at
        self.send_interval=send_interval
        self.rate_policy=rate_policy
        self.structural_auto=structural_auto

    @property
    def effective_interval(self):
        return self.rate_policy.interval if self.rate_policy is not None else self.send_interval

    def one(self,sql,args=()):
        return self.db.execute(sql,args).fetchone()[0]

    def counts(self,sql,args=()):
        return {r[0]:r[1] for r in self.db.execute(sql,args)}

    def jobs(self):
        return {(r[0],r[1]):r[2] for r in self.db.execute("SELECT stage,state,count(*) FROM jobs GROUP BY stage,state")}

    def jobline(self,jobs,stage):
        return " | ".join(f"{STATES[s]}: {fmt(jobs.get((stage,s),0))}" for s in ("active","done","queued","held"))

    def ready_count(self):
        # Match the current ordinary publisher eligibility, but count unique
        # names rather than outputs. This is a snapshot, not an admission promise.
        return self.one("""WITH blocked AS (
            SELECT edz_name_key(o.part_key,o.path) AS name FROM publish p JOIN outputs o ON o.id=p.output_id
            WHERE p.destination_id=?
            UNION SELECT edz_name_key(o.part_key,o.path) FROM update_requests u JOIN outputs o ON o.id=u.output_id WHERE u.state<>'posted'
        ), candidates AS (
            SELECT DISTINCT edz_name_key(o.part_key,o.path) AS name FROM outputs o
            JOIN output_validation v ON v.output_id=o.id JOIN source_files f ON f.chat_id=o.chat_id AND f.message_id=o.message_id
            WHERE o.sha256=v.sha256 AND (v.generated=0 OR v.approval IS NOT NULL OR ?=1)
            AND (o.part_key LIKE '@edz-file:%' OR f.kind='edz')
            AND NOT EXISTS(SELECT 1 FROM update_requests u WHERE u.chat_id=o.chat_id AND u.message_id=o.message_id)
        ) SELECT count(*) FROM candidates c WHERE NOT EXISTS(SELECT 1 FROM blocked b WHERE b.name=c.name)
        AND NOT EXISTS(SELECT 1 FROM receipts r WHERE r.destination_id=? AND r.part_key=c.name)""",
        (self.dest,int(self.structural_auto),self.dest))

    def flags(self):
        return (bool(self.one("SELECT paused FROM runtime_control")),
            bool(self.one("SELECT enabled FROM publish_policy")),
            name_ready(self.control.db,self.dest),
            self.one("SELECT count(*) FROM incidents WHERE resolved=0"))

    def flood(self):
        r=self.db.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
        return f"⏳ Đến {stamp(r[0])} (còn {duration(r[0]-self.clock())})" if r and r[0]>self.clock() else "Không có thời gian chờ đang hiệu lực"

    def storage(self):
        d=shutil.disk_usage(self.data)
        return [f"Tổng: {gib(d.total)} | Đã dùng: {gib(d.used)}",f"Trống: {gib(d.free)} ({100*d.free/d.total:.1f}%)",
            f"Dự trữ tải: {gib(RESERVE)} | Dự phòng xử lý: {gib(PROCESS_HEADROOM)}",
            "⚠️ Dung lượng thấp" if d.free<RESERVE+PROCESS_HEADROOM else "Dung lượng trên ngưỡng dự trữ"]

    def publication(self):
        p=self.counts("SELECT state,count(*) FROM publish GROUP BY state")
        a=self.counts("SELECT stage,count(*) FROM publish_attempts GROUP BY stage")
        pending=0
        rate=None
        if self.one("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='publisher_v4_queue'"):
            pending=self.one("SELECT count(*) FROM publisher_v4_queue q JOIN publish_attempts a USING(token) WHERE q.ack_at IS NOT NULL AND a.stage='ambiguous'")
        if self.one("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='publisher_v4_confirmed'"):
            rate=self.one("SELECT count(*) FROM publisher_v4_confirmed WHERE verified_at>=? AND ack_at IS NOT NULL",(self.clock()-3600,))
        return [f"Xác minh ACK 1 giờ: {fmt(rate) if rate is not None else 'chưa đo'}",f"Đã đăng xác nhận: {fmt(p.get('posted',0))}",f"Đang chuẩn bị/gửi: {fmt(p.get('claimed',0))}",
            f"ACK chờ xác minh: {fmt(pending)} | Chưa rõ kết quả: {fmt(max(0,a.get('ambiguous',0)-pending))} | Giữ: {fmt(a.get('held',0))}",
            f"Tên đủ điều kiện chờ đăng: {fmt(self.ready_count())}"]

    def cleanup(self):
        r=self.db.execute("SELECT count(*),COALESCE(sum(size_bytes),0) FROM cleanup_journal WHERE state='cleaned'").fetchone()
        return f"Dọn cục bộ: {fmt(r[0])} file | {gib(r[1])} theo nhật ký"

    def inventory(self):
        n=self.one("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=? AND part_key LIKE '@edz-file:%'",(self.dest,))
        c=self.counts("SELECT state,count(*) FROM caption_fill_queue WHERE destination_id=? GROUP BY state",(self.dest,))
        r=self.db.execute("SELECT cursor,complete FROM filename_inventory WHERE destination_id=?",(self.dest,)).fetchone()
        return [f"Kho tên EDZ: {fmt(n)}",f"Kiểm kê tên: {'Hoàn thành' if r and r[1] else 'Chờ cập nhật'} | Checkpoint: {r[0] if r else 0}",
            f"Caption: {fmt(c.get('done',0))} đã xử lý | {fmt(c.get('queued',0))} chờ | {fmt(c.get('held',0))} giữ kiểm tra"]

    def render(self,page="home"):
        if page not in PAGES: page="home"
        j=self.jobs()
        paused,upload,inv,inc=self.flags()
        lines=["⚙️ OUMIJIA EDZ • CONTROL CENTER",PAGES[page],f"🕒 {stamp(self.clock())} (UTC+7)","━━━━━━━━━━━━━━━━━━━━"]
        if page=="home":
            lines += ["🟡 TẠM DỪNG" if paused else ("🟢 ĐANG VẬN HÀNH" if upload and inv else "🟡 CHỜ ĐIỀU KIỆN ĐĂNG"),
                *self.inventory(),f"Nguồn bật: {self.one('SELECT count(*) FROM sources WHERE enabled=1')} | Sự cố mở: {inc}",
                "", "📥 Tải xuống",self.jobline(j,"download"),"⚙️ Xử lý EDZ",self.jobline(j,"process"),
                "📤 Đăng file",*self.publication(),self.cleanup(),"💾 "+self.storage()[1],"Telegram: "+self.flood()]
        elif page=="downloads":
            lines += [self.jobline(j,"download")]
            for r in self.db.execute("""SELECT f.name,f.size_bytes,COALESCE(d.durable_bytes,0),j.id FROM jobs j
                JOIN source_files f USING(chat_id,message_id) LEFT JOIN download_state d ON d.job_id=j.id
                WHERE j.stage='download' AND j.state='active' ORDER BY j.id LIMIT 3"""):
                pct=min(100,100*r[2]/r[1])
                lines += [f"#{r[3]} {short(r[0],130)}",f"  {pct:.1f}% | {gib(r[2])} / {gib(r[1])}"]
            lines += ["Tiến độ theo byte đã ghi bền vững."]
        elif page=="processing":
            lines += [self.jobline(j,"process")]
            for r in self.db.execute("""SELECT j.id,f.name,f.kind,p.member_count,
                (SELECT count(*) FROM process_members m WHERE m.job_id=j.id AND m.state='done')
                FROM jobs j JOIN source_files f USING(chat_id,message_id) LEFT JOIN process_plan p ON p.job_id=j.id
                WHERE j.stage='process' AND j.state='active' ORDER BY j.id LIMIT 3"""):
                lines += [f"#{r[0]} {short(r[1],130)} ({r[2]})",
                    f"  Thành viên: {r[4]}/{r[3]}" if r[3] is not None else "  Đang lập kế hoạch"]
            lines += ["EDZ trực tiếp: tách theo Part. 7z: giữ nguyên EDZ thành viên; đủ bộ volume mới xử lý."]
        elif page in ("publish","bots"):
            lines += [*self.publication(),f"Upload: {'Bật' if upload else 'Tắt'} | Khoảng gửi: {self.effective_interval:g}s",self.flood()]
            for r in self.db.execute("""SELECT a.slot,
                (SELECT count(*) FROM publish_attempts p WHERE p.slot=a.slot AND p.stage='posted'),
                (SELECT count(*) FROM publish_attempts p WHERE p.slot=a.slot AND p.stage IN ('preparing','sending')),
                (SELECT count(*) FROM publish_attempts p WHERE p.slot=a.slot AND p.stage='ambiguous'),
                (SELECT count(*) FROM publish_attempts p WHERE p.slot=a.slot AND p.stage='held')
                FROM publisher_accounts a ORDER BY a.slot"""):
                lines += [f"Bot {r[0]:02d}: {fmt(r[1])} đăng | {r[2]} chạy | {r[3]} chưa rõ | {r[4]} giữ"]
            lines += ["2 tài khoản Reader; 3 tác vụ tải. Bot 04 kiêm Control/Notify.",
                      "Số liệu theo SQLite, không phải kiểm tra kết nối trực tiếp."]
        elif page=="sources":
            for r in self.db.execute("""SELECT s.chat_id,s.enabled,s.checkpoint,ss.initial_complete,
                EXISTS(SELECT 1 FROM manual_sources m WHERE m.chat_id=s.chat_id)
                FROM sources s LEFT JOIN source_scan_status ss USING(chat_id) ORDER BY s.chat_id LIMIT 20"""):
                lines += [f"{r[0]} | {'Bật' if r[1] else 'Tắt'} | checkpoint {r[2]}",
                    f"  {'Thủ công' if r[4] else ('Đã quét' if r[3] else 'Chưa quét xong')}"]
            lines += ["Thêm: /addsource ID | Tắt: /disablesource ID","Gửi link t.me hoặc /addfile LINK để nhập file."]
        elif page=="queue":
            lines += [self.jobline(j,"download"),self.jobline(j,"process"),*self.publication()]
            for r in self.db.execute("""SELECT j.id,j.stage,j.state,f.name FROM jobs j JOIN source_files f USING(chat_id,message_id)
                WHERE j.state IN ('active','queued','held') ORDER BY CASE j.state WHEN 'active' THEN 0 WHEN 'held' THEN 1 ELSE 2 END,j.id LIMIT 12"""):
                lines += [f"#{r[0]} {r[1]} / {STATES.get(r[2],r[2])}: {short(r[3],80)}"]
            lines += ["Hiển thị tối đa 12 tác vụ."]
        elif page=="storage":
            lines += [*self.storage(),self.cleanup()]
            n=self.one("SELECT COALESCE(sum(reserved_bytes),0) FROM download_state")
            lines += [f"Đặt trước tải: {gib(n)}","Không xóa file chưa xác nhận."]
        elif page=="database":
            lines += [*self.inventory(),f"Schema SQLite: {self.one('PRAGMA user_version')}",
                f"Journal: {self.one('PRAGMA journal_mode')}",f"Sự cố mở: {inc}",
                "Không chạy integrity_check nặng trong Dashboard."]
        elif page=="errors":
            lines += [f"Sự cố mở: {inc}",*self.publication(),self.flood()]
            for r in self.db.execute("""SELECT stage,reason,count(*) FROM publish_attempts WHERE stage IN ('ambiguous','held')
                GROUP BY stage,reason ORDER BY count(*) DESC LIMIT 10"""):
                lines += [f"{STATES.get(r[0],r[0])}: {short(r[1] or 'Chưa có lý do',100)} × {r[2]}"]
            for r in self.db.execute("SELECT reason,count(*) FROM download_state WHERE reason IS NOT NULL GROUP BY reason ORDER BY count(*) DESC LIMIT 5"):
                lines += [f"Tải: {short(r[0],100)} × {r[1]}"]
            lines += ["/held: hồ sơ giữ kiểm tra. Không tự đăng lại ambiguous."]
        elif page=="reports":
            lines += [*self.inventory(),*self.publication(),self.jobline(j,"download"),self.jobline(j,"process"),self.cleanup(),
                "Thống kê tích lũy của SQLite (không phải báo cáo riêng ngày)."]
        elif page=="system":
            lines += [f"Runtime: {duration(self.clock()-self.started_at)}",f"Tạm dừng: {'Có' if paused else 'Không'} | Upload: {'Bật' if upload else 'Tắt'}",*self.storage(),self.flood(),
                "Heartbeat gần nhất (không khẳng định kết nối Telegram):"]
            for r in self.db.execute("SELECT worker,state,last_seen FROM worker_heartbeats ORDER BY worker LIMIT 22"):
                lines += [f"{short(r[0],35)}: {short(r[1],20)} • {duration(self.clock()-r[2])} trước"]
            try:
                mem=Path("/sys/fs/cgroup/memory.current").read_text().strip()
                cap=Path("/sys/fs/cgroup/memory.max").read_text().strip()
                lines += [f"RAM container: {gib(int(mem))} / {gib(int(cap)) if cap.isdigit() else 'không giới hạn'}"]
            except (OSError,ValueError): pass
        elif page=="backups":
            root=self.data/"backups"
            snapshots=sorted(root.glob("*.sqlite3")) if root.is_dir() else []
            lines += [f"SQLite tuần gần nhất: {short(snapshots[-1].name) if snapshots else 'Chưa thấy bản sao lưu'}"]
            for r in self.db.execute("SELECT origin,state,finished_at FROM source_backups ORDER BY requested_at DESC LIMIT 5"):
                lines += [f"Mã nguồn: {r[0]} / {STATES.get(r[1],r[1])} | {stamp(r[2]) if r[2] else 'Chưa xong'}"]
            lines += ["Nút sao lưu tạo yêu cầu mã nguồn; phụ thuộc worker backup trên host.",
                "Không gửi SQLite, token hoặc session qua Telegram."]
        elif page=="actions":
            lines += [f"Tạm dừng: {'Có' if paused else 'Không'} | Upload: {'Bật' if upload else 'Tắt'}",
                "Chọn thao tác, sau đó xác nhận trong 2 phút. Tạm dừng không hủy công việc đang chạy."]
        elif page=="settings":
            lines += [f"Khoảng gửi chung: {self.effective_interval:g} giây","Đối soát: 5 phút/bot",
                "3 tải đồng thời / 1 xử lý / 4 publisher",f"Giới hạn nhóm hiện tại: {gib(MAX_GROUP)}",
                "Chống trùng theo tên EDZ. Không tự ghi đè bản khác SHA.",
                self.rate_policy.status() if self.rate_policy else "Thông số vận hành chỉ đọc; sửa cấu hình cần triển khai riêng."]
        elif page=="help":
            lines += ["/start /menu /status: mở Dashboard","/addfile LINK hoặc gửi link t.me: nhập file",
                "/addsource ID /disablesource ID: quản lý nguồn","/updatefile LINK PART: yêu cầu cập nhật EDZ trực tiếp",
                "/confirmupdate ID SHA256: xác nhận đúng bản cập nhật","/pause /resume /pause_upload /resume_upload: điều khiển",
                "/held /errors /queue /backup /backupstatus: kiểm tra",
                "/speed /benchmark /limit: hiệu suất và tốc độ chung",
                "/downloads queued|active|done|held [trang]: danh sách tải",
                "Chỉ quản trị viên được phép thao tác; không có lệnh shell hoặc xóa từ xa."]
        return "\n".join(lines)[:3500]

    def keyboard(self,page="home"):
        if page=="home":
            keys=list(PAGES)
            rows=[[btn(PAGES[k],"page:"+k) for k in keys[i:i+2]] for i in range(0,len(keys),2)]
        elif page in ("actions","backups"):
            keys=list(ACTIONS) if page=="actions" else ["backup"]
            rows=[[btn(ACTIONS[k][0],"ask:"+k) for k in keys[i:i+2]] for i in range(0,len(keys),2)]
        elif page=="downloads":
            rows=[[btn(LABELS[a],"dl:"+a+":1"),btn(LABELS[b],"dl:"+b+":1")] for a,b in (("active","queued"),("done","held"))]
        elif page=="sources":
            rows=[[btn(ACTIONS["scan"][0],"ask:scan")]]
        else: rows=[]
        if page!="home": rows.append([btn("⬅ Tổng quan","page:home"),btn("🔄 Làm mới","page:"+page)])
        return {"inline_keyboard":rows}

class ControlUI:
    def __init__(self,control,dashboard,api):
        self.control,self.dashboard,self.api=control,dashboard,api

    async def send(self,text,keyboard=None):
        params={"chat_id":self.control.chat,"text":text}
        if keyboard is not None: params["reply_markup"]=json.dumps(keyboard,ensure_ascii=False)
        return await asyncio.to_thread(self.api.call,"sendMessage",**params)

    async def show(self,page):
        return await self.send(self.dashboard.render(page),self.dashboard.keyboard(page))

    async def show_downloads(self,state,page=1):
        text,page,pages=download_page(self.dashboard.db,state,page)
        rows=[]
        nav=[]
        if page>1: nav.append(btn("⬅ Trước",f"dl:{state}:{page-1}"))
        if page<pages: nav.append(btn("Sau ➡",f"dl:{state}:{page+1}"))
        if nav: rows.append(nav)
        rows.append([btn("📥 Tải xuống","page:downloads"),btn("🔄 Làm mới",f"dl:{state}:{page}")])
        return await self.send(text,{"inline_keyboard":rows})

    async def show_overview_report(self):
        j=self.dashboard.jobs()
        text="\n".join(["⚙️ OUMIJIA EDZ • BÁO CÁO ĐỊNH KỲ",
            stamp(self.dashboard.clock()),self.dashboard.jobline(j,"download"),
            self.dashboard.jobline(j,"process"),*self.dashboard.publication(),
            self.dashboard.cleanup(),self.dashboard.storage()[1],
            "Telegram: "+self.dashboard.flood(),"",overview_preview(self.dashboard.db)])
        return await self.send(text[:3900],self.dashboard.keyboard("downloads"))

    async def answer(self,callback,text=""):
        try:
            await asyncio.to_thread(self.api.call,"answerCallbackQuery",callback_query_id=callback,text=text)
        except PublishHeld:
            # Expired callback or rejected acknowledgement must not trap polling.
            pass

    async def handle_update(self,item):
        q=item.get("callback_query")
        if isinstance(q,dict):
            cid=q.get("id")
            chat=(q.get("message") or {}).get("chat",{}).get("id")
            sender=q.get("from",{}).get("id")
            uid=item.get("update_id")
            if not isinstance(cid,str): return
            if not self.control._authorized(chat,sender,uid):
                await self.answer(cid,"Không có quyền điều khiển.")
                return
            data=q.get("data")
            await self.answer(cid)
            if not isinstance(data,str) or len(data.encode())>64: return
            if data.startswith("edz:page:") and data[9:] in PAGES:
                await self.show(data[9:])
            elif data.startswith("edz:dl:"):
                match=re.fullmatch(r"edz:dl:(queued|active|done|held):([1-9][0-9]{0,5})",data)
                if match: await self.show_downloads(match[1],int(match[2]))
            elif data.startswith("edz:ask:") and data[8:] in ACTIONS:
                key=data[8:]
                until=int(self.dashboard.clock())+120
                # The initiating Telegram update identifies the confirmation.
                # Repeated clicks of the same confirmation reuse one audit key.
                data=f"ok:{key}:{sender}:{until}:{uid}"
                if len(("edz:"+data).encode())>64:
                    await self.send("Không thể tạo xác nhận; dùng lệnh quản trị.")
                    return
                await self.send("Xác nhận: "+ACTIONS[key][0],
                    {"inline_keyboard":[[btn("✅ Xác nhận",data),btn("❌ Hủy","page:actions")]]})
            elif data.startswith("edz:ok:"):
                m=re.fullmatch(r"edz:ok:([a-z_]+):([0-9]+):([0-9]+):([0-9]+)",data)
                if not m or m[1] not in ACTIONS or int(m[2])!=sender or not 0<int(m[4])<uid or not 0<=int(m[3])-self.dashboard.clock()<=120:
                    await self.send("Xác nhận hết hạn hoặc không thuộc tài khoản của bạn.")
                    return
                result=await self.control.handle_callback(chat,sender,int(m[4]),ACTIONS[m[1]][1])
                if result: await self.send("Kết quả: "+short(result,500),self.dashboard.keyboard("actions"))
            return
        msg=item.get("message") or {}
        chat=msg.get("chat",{}).get("id")
        sender=msg.get("from",{}).get("id")
        mid=msg.get("message_id")
        text=msg.get("text")
        if not self.control._authorized(chat,sender,mid) or not isinstance(text,str): return
        text=text.strip()
        if not text.startswith(("/","https://t.me/")): return
        if text.startswith("/"):
            head,*rest=text.split(maxsplit=1)
            text=head.split("@",1)[0]+(" "+rest[0] if rest else "")
        match=re.fullmatch(r"/downloads (queued|active|done|held)(?: ([1-9][0-9]{0,5}))?",text.lower())
        if match:
            await self.show_downloads(match[1],int(match[2] or 1))
            return
        if text.lower() in COMMANDS:
            await self.show(COMMANDS[text.lower()])
            return
        result=await self.control.handle(chat,sender,mid,text)
        if result: await self.send(result,self.dashboard.keyboard("home"))
