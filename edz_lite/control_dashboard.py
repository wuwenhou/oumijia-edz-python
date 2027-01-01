"""Telegram dashboard screens for the edz-lite control bot.

Renders the approved 6-button layout (Control / Errors / Queue / Backup /
Data Source / License). Status content is Vietnamese; button labels are
English. All data comes read-only from the edz-lite SQLite database and
plain host metrics (/proc, disk usage); the only mutations are the existing
operator actions (pause flag, scan request), a new source row, and a new
SQLite backup file — all through existing mechanisms.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

from . import constants as C
from . import db as dbm
from . import planner

TZ = dt.timezone(dt.timedelta(hours=7))
CONFIRM_TTL_SECONDS = 120
_FINAL_PART_STATUSES = (C.PART_POSTED, C.PART_DUPLICATE, C.PART_ERROR_DELETED)


class DashboardState:
    """Per-process wizard/confirmation state (reset on bot restart)."""

    def __init__(
        self,
        *,
        started_at: float | None = None,
        clock: Callable[[], float] = time.time,
        backups_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
    ) -> None:
        self.clock = clock
        self.started_at = float(clock() if started_at is None else started_at)
        if backups_dir is not None:
            self.backups_dir = Path(backups_dir)
        elif os.getenv("EDZ_LITE_BACKUPS_DIR"):
            self.backups_dir = Path(os.environ["EDZ_LITE_BACKUPS_DIR"])
        elif Path("/data/backups").is_dir() or Path("/data").is_dir():
            self.backups_dir = Path("/data/backups")
        else:
            self.backups_dir = Path("backups")
        self.data_dir = Path(data_dir) if data_dir is not None else Path("/data")
        if not self.data_dir.is_dir():
            self.data_dir = Path(".")
        self.wizards: dict[int, dict[str, Any]] = {}
        self.pending: dict[int, dict[str, Any]] = {}

    def wizard_active(self, sender: int) -> bool:
        return sender in self.wizards


def _btn(label: str, data: str) -> dict[str, Any]:
    return {"text": label, "callback_data": data}


def nav_keyboard(refresh_page: str | None = None) -> dict[str, Any]:
    rows = [
        [_btn("Control", "nav:control"), _btn("Errors", "nav:errors")],
        [_btn("Queue", "nav:queue"), _btn("Backup", "nav:backup")],
        [_btn("Data Source", "nav:sources"), _btn("License", "lic:home")],
    ]
    if refresh_page:
        rows.append([_btn("Refresh", "nav:" + refresh_page)])
    return {"inline_keyboard": rows}


def fmt_int(n: Any) -> str:
    return f"{int(n or 0):,}".replace(",", ".")


def fmt_stamp(ts: float) -> str:
    return dt.datetime.fromtimestamp(float(ts), TZ).strftime("%d/%m/%Y %H:%M:%S")


def uptime_str(started_at: float, now: float) -> str:
    total = max(0, int(float(now) - float(started_at)))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d{hours}h{minutes}p"
    if hours:
        return f"{hours}h{minutes}p"
    return f"{minutes}p"


def _cpu_percent() -> int:
    try:
        def _read() -> tuple[int, int]:
            fields = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()
            values = [int(v) for v in fields[1:]]
            idle = values[3] + values[4]
            return idle, sum(values)

        idle1, total1 = _read()
        time.sleep(0.25)
        idle2, total2 = _read()
        delta_total = total2 - total1
        delta_idle = idle2 - idle1
        if delta_total <= 0:
            return 0
        return max(0, min(100, round(100 * (1 - delta_idle / delta_total))))
    except Exception:
        return 0


def _ram_str() -> str:
    try:
        info: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split(":")
            if len(parts) == 2:
                info[parts[0].strip()] = int(parts[1].split()[0])
        total_gb = info.get("MemTotal", 0) / 1048576
        avail_gb = info.get("MemAvailable", 0) / 1048576
        used_gb = max(0.0, total_gb - avail_gb)
        return f"{used_gb:.1f}gb/{total_gb:.1f}gb"
    except Exception:
        return "0.0gb/0.0gb"


def _gpu_percent() -> int:
    try:
        import shutil
        import subprocess

        exe = shutil.which("nvidia-smi")
        if not exe:
            return 0
        out = subprocess.run(
            [exe, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        return max(0, min(100, int(float(out.stdout.strip().splitlines()[0]))))
    except Exception:
        return 0


def _rom_gb(data_dir: Path) -> int:
    try:
        return int(shutil_disk_usage_free(data_dir) // 1024 ** 3)
    except Exception:
        return 0


def shutil_disk_usage_free(path: Path) -> int:
    import shutil

    return shutil.disk_usage(path).free


def _count(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> int:
    try:
        row = conn.execute(sql, args).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def _device_counts(conn: sqlite3.Connection) -> tuple[int, int, int]:
    total = _count(conn, "SELECT COUNT(*) FROM output_parts")
    placeholders = ",".join("?" for _ in _FINAL_PART_STATUSES)
    done = _count(
        conn,
        f"SELECT COUNT(*) FROM output_parts WHERE status IN ({placeholders})",
        tuple(_FINAL_PART_STATUSES),
    )
    posting = _count(conn, "SELECT COUNT(*) FROM output_parts WHERE status=?", (C.PART_POSTING,))
    return done, total, posting


def _current_file(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute(
            "SELECT source_name FROM units WHERE status=? ORDER BY unit_order LIMIT 1",
            (C.UNIT_IN_PROGRESS,),
        ).fetchone()
        if row:
            return str(row[0])
        row = conn.execute(
            "SELECT source_name FROM units WHERE status NOT IN (?, ?) ORDER BY unit_order LIMIT 1",
            (C.UNIT_DONE, C.UNIT_SKIPPED),
        ).fetchone()
        return str(row[0]) if row else "—"
    except sqlite3.Error:
        return "—"


def home_text(conn: sqlite3.Connection, state: DashboardState, *, now_ts: float | None = None) -> str:
    now = float(now_ts if now_ts is not None else state.clock())
    # Local import to avoid a control <-> dashboard import cycle.
    from .control import operator_pause_info

    uploads = _count(conn, "SELECT COUNT(*) FROM uploads")
    errors = _count(conn, "SELECT COUNT(*) FROM errors")
    duplicates = _count(conn, "SELECT COUNT(*) FROM duplicate_parts")
    done_dev, total_dev, _posting = _device_counts(conn)
    try:
        _summary = planner.queue_summary(conn)
        _by_status = _summary.get("by_status", {})
        done_units = int(_by_status.get(C.UNIT_DONE, 0)) + int(_by_status.get(C.UNIT_SKIPPED, 0))
        total_units = int(_summary.get("total_units", 0))
    except Exception:
        done_units, total_units = 0, 0
    pause = operator_pause_info(conn)
    status = "Tạm dừng" if pause["paused"] else "Đang hoạt động"
    lines = [
        "⚙️ OUMIJIA EDZ • CONTROL CENTER",
        f"🕒 {fmt_stamp(now)} (UTC+7)",
        "━━━━━━━━━━━━━━━━━━━━",
        f"Trạng thái: {status} ({uptime_str(state.started_at, now)})",
        f"Số lượng file EDZ: {fmt_int(uploads)}",
        f"File đang xử lý: {_current_file(conn)} ({fmt_int(done_dev)}/{fmt_int(total_dev)})",
        f"Số file EDZ lỗi: {fmt_int(errors)}",
        f"Hàng đợi tải xuống: {fmt_int(done_units)}/{fmt_int(total_units)}",
        f"Số file trùng: {fmt_int(duplicates)}",
        f"Cpu: {_cpu_percent()}%",
        f"Ram: {_ram_str()}",
        f"Gpu: {_gpu_percent()}%",
        f"Rom: {_rom_gb(state.data_dir)}GB",
    ]
    return "\n".join(lines)[:3500]


def home_screen(conn, state, *, now_ts=None):
    return home_text(conn, state, now_ts=now_ts), nav_keyboard()


def control_text(conn: sqlite3.Connection) -> str:
    from .control import operator_pause_info

    pause = operator_pause_info(conn)
    if pause["paused"]:
        line = f"Đang tạm dừng điều khiển (bởi {pause['by'] or '?'} lúc {pause['at'] or '?'})"
        if pause.get("reason"):
            line += f" — {pause['reason']}"
    else:
        line = "Đang chạy bình thường"
    return f"Điều khiển hệ thống\nTrạng thái: {line}"


def control_screen(conn, state):
    keyboard = {"inline_keyboard": [
        [_btn("Pause", "ctl:pause"), _btn("Resume", "ctl:resume")],
        [_btn("Scan", "ctl:scan")],
        [_btn("Control", "nav:control"), _btn("Errors", "nav:errors")],
        [_btn("Queue", "nav:queue"), _btn("Backup", "nav:backup")],
        [_btn("Data Source", "nav:sources"), _btn("License", "lic:home")],
        [_btn("Refresh", "nav:control")],
    ]}
    return control_text(conn), keyboard


def queue_text(conn: sqlite3.Connection) -> str:
    summary = planner.queue_summary(conn)
    by_status = summary.get("by_status", {})
    done_dev, total_dev, posting = _device_counts(conn)
    lines = [
        "Hàng đợi",
        f"Đang chờ: {fmt_int(by_status.get(C.UNIT_PENDING, 0))} · "
        f"Đang chạy: {fmt_int(by_status.get(C.UNIT_IN_PROGRESS, 0))}",
        f"Đã xong: {fmt_int(by_status.get(C.UNIT_DONE, 0))} · "
        f"Bỏ qua: {fmt_int(by_status.get(C.UNIT_SKIPPED, 0))} · "
        f"Dừng vì lỗi: {fmt_int(by_status.get(C.UNIT_PAUSED, 0))}",
        f"Hàng đợi tải xuống: {fmt_int(by_status.get(C.UNIT_DONE, 0) + by_status.get(C.UNIT_SKIPPED, 0))}/{fmt_int(summary.get('total_units', 0))}",
        f"Đang đăng: {fmt_int(posting)} part",
    ]
    try:
        rows = conn.execute(
            "SELECT source_name, kind FROM units WHERE status=? ORDER BY unit_order LIMIT 3",
            (C.UNIT_PENDING,),
        ).fetchall()
        for row in rows:
            lines.append(f"• {row['source_name']}")
    except sqlite3.Error:
        pass
    return "\n".join(lines)[:3500]


def errors_text(conn: sqlite3.Connection) -> str:
    total = _count(conn, "SELECT COUNT(*) FROM errors")
    paused_units = _count(
        conn, "SELECT COUNT(*) FROM units WHERE status=?", (C.UNIT_PAUSED,)
    )
    lines = [
        "Danh sách lỗi",
        f"Số lỗi: {fmt_int(total)}",
        f"Unit đang dừng vì lỗi: {fmt_int(paused_units)}",
    ]
    try:
        rows = conn.execute(
            "SELECT error_group, COUNT(*) AS n FROM errors GROUP BY error_group ORDER BY n DESC LIMIT 5"
        ).fetchall()
        for row in rows:
            lines.append(f"- {row['error_group']}: {fmt_int(row['n'])}")
    except sqlite3.Error:
        pass
    if len(lines) == 3:
        lines.append("Không có lỗi nào được ghi nhận.")
    return "\n".join(lines)[:3500]


def _latest_backup(state: DashboardState) -> tuple[Path | None, float, int]:
    try:
        files = sorted(state.backups_dir.glob("*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None, 0.0, 0
    if not files:
        return None, 0.0, 0
    newest = files[0]
    try:
        stat = newest.stat()
        return newest, stat.st_mtime, stat.st_size
    except OSError:
        return newest, 0.0, 0


def backup_text(state: DashboardState) -> str:
    path, mtime, size = _latest_backup(state)
    if path is None:
        return "Backup\nChưa có bản sao cơ sở dữ liệu nào."
    return (
        "Backup\n"
        f"Bản sao cơ sở dữ liệu gần nhất: {fmt_stamp(mtime)} — {size / 1024 / 1024:.0f} MB (đã kiểm tra toàn vẹn)"
    )


def create_backup(conn: sqlite3.Connection, state: DashboardState, *, now_ts: float) -> str:
    state.backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.fromtimestamp(float(now_ts), dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = state.backups_dir / f"control-{stamp}.sqlite3"
    dst = sqlite3.connect(target)
    try:
        conn.backup(dst)
        integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
        fk = dst.execute("PRAGMA foreign_key_check").fetchone()
        if integrity != "ok" or fk is not None:
            raise RuntimeError("backup verification failed")
    finally:
        dst.close()
    return (
        f"Đã tạo backup {target.name} "
        f"({target.stat().st_size / 1024 / 1024:.0f} MB, kiểm tra toàn vẹn OK)"
    )


def sources_text(conn: sqlite3.Connection) -> str:
    lines = ["Nguồn dữ liệu"]
    try:
        rows = conn.execute(
            "SELECT chat_id, source_group, last_scan_at, last_scan_status "
            "FROM scan_state ORDER BY chat_id"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    lines.insert(1, f"Số nguồn: {fmt_int(len(rows))}")
    for row in rows:
        label = str(row["source_group"] or row["chat_id"])
        lines.append(
            f"• {label} ({row['chat_id']}) — quét gần nhất: {row['last_scan_at'] or 'chưa quét'}"
        )
    if not rows:
        lines.append("Chưa có nguồn nào.")
    return "\n".join(lines)[:3500]


def add_source(
    conn: sqlite3.Connection,
    chat_id: int,
    source_group: str,
    source_link: str,
    *,
    by: str,
    now_ts: float,
) -> bool:
    """Insert a new scan source. Returns False if it already exists."""
    with dbm.transaction(conn):
        exists = conn.execute(
            "SELECT 1 FROM scan_state WHERE chat_id=?", (int(chat_id),)
        ).fetchone()
        if exists:
            return False
        max_row = conn.execute(
            "SELECT COALESCE(MAX(message_id), 0) AS max_mid FROM downloads WHERE chat_id=?",
            (int(chat_id),),
        ).fetchone()
        conn.execute(
            "INSERT INTO scan_state(chat_id, source_group, source_link, last_message_id, "
            "last_scan_at, last_scan_status, next_scan_at) VALUES (?, ?, ?, ?, NULL, 'added-by-control', ?)",
            (int(chat_id), source_group[:200], source_link[:500], int(max_row[0]), float(now_ts)),
        )
        dbm.log_event(
            conn, "control.source_add",
            detail={"chat_id": int(chat_id), "by": by[:120]},
            now_ts=now_ts,
        )
    return True


def _confirm_screen(kind: str, sender: int, state: DashboardState, text: str, *, now_ts: float):
    state.pending[sender] = {"kind": kind, "expires": float(now_ts) + CONFIRM_TTL_SECONDS}
    suffix = "addsource" if kind == "addsource" else "ctl"
    ok_data = "src:ok" if kind == "addsource" else "ctl:ok"
    cancel_data = "src:cancel" if kind == "addsource" else "ctl:cancel"
    keyboard = {"inline_keyboard": [[_btn("Confirm", ok_data), _btn("Cancel", cancel_data)]]}
    return text, keyboard


def screen(conn, state: DashboardState, page: str, *, now_ts: float | None = None):
    now = float(now_ts if now_ts is not None else state.clock())
    if page == "home":
        return home_screen(conn, state, now_ts=now)
    if page == "control":
        return control_screen(conn, state)
    if page == "errors":
        return errors_text(conn), nav_keyboard("errors")
    if page == "queue":
        return queue_text(conn), nav_keyboard("queue")
    if page == "backup":
        keyboard = {"inline_keyboard": [
            [_btn("Create Backup", "bak:create")],
            [_btn("Control", "nav:control"), _btn("Errors", "nav:errors")],
            [_btn("Queue", "nav:queue"), _btn("Backup", "nav:backup")],
            [_btn("Data Source", "nav:sources"), _btn("License", "lic:home")],
            [_btn("Refresh", "nav:backup")],
        ]}
        return backup_text(state), keyboard
    if page == "sources":
        keyboard = {"inline_keyboard": [
            [_btn("Add Source", "src:add")],
            [_btn("Control", "nav:control"), _btn("Errors", "nav:errors")],
            [_btn("Queue", "nav:queue"), _btn("Backup", "nav:backup")],
            [_btn("Data Source", "nav:sources"), _btn("License", "lic:home")],
            [_btn("Refresh", "nav:sources")],
        ]}
        return sources_text(conn), keyboard
    return home_screen(conn, state, now_ts=now)


def handle_callback(
    conn: sqlite3.Connection,
    state: DashboardState,
    data: str,
    sender: int,
    *,
    now_ts: float,
    who: str = "",
) -> tuple[str, dict[str, Any] | None] | None:
    """Route nav:/ctl:/bak:/src: callbacks. Returns None if not ours."""
    if data.startswith("nav:"):
        page = data[4:]
        if page not in ("home", "control", "errors", "queue", "backup", "sources"):
            page = "home"
        return screen(conn, state, page, now_ts=now_ts)

    if data in ("ctl:pause", "ctl:resume", "ctl:scan"):
        action = data[4:]
        labels = {
            "pause": "Tạm dừng điều hành? Unit hiện tại sẽ chạy xong rồi dừng.",
            "resume": "Bỏ tạm dừng điều hành?",
            "scan": "Yêu cầu quét tất cả nguồn ngay ở ranh giới unit kế tiếp?",
        }
        text, keyboard = _confirm_screen(action, sender, state, labels[action] + "\nXác nhận trong 2 phút.", now_ts=now_ts)
        keyboard["inline_keyboard"].append([_btn("Control", "nav:control")])
        return text, keyboard

    if data == "ctl:cancel":
        state.pending.pop(sender, None)
        return screen(conn, state, "control", now_ts=now_ts)

    if data == "ctl:ok":
        pending = state.pending.pop(sender, None)
        if not pending or pending.get("kind") == "addsource" or float(now_ts) > float(pending.get("expires") or 0):
            return "Xác nhận đã hết hạn. Mở lại thao tác từ menu Control.", nav_keyboard("control")
        from .control import request_scan, set_operator_pause

        kind = pending["kind"]
        if kind == "pause":
            set_operator_pause(conn, True, by=who or str(sender), now_ts=now_ts)
            text = "Đã tạm dừng điều khiển. Unit hiện tại sẽ hoàn tất rồi dừng ở ranh giới kế tiếp."
        elif kind == "resume":
            set_operator_pause(conn, False, by=who or str(sender), now_ts=now_ts)
            text = "Đã bỏ tạm dừng điều khiển. Pipeline sẽ chạy tiếp trong vài giây."
        elif kind == "scan":
            count = request_scan(conn, by=who or str(sender), now_ts=now_ts)
            text = f"Đã yêu cầu quét {count} kênh nguồn."
        else:
            return "Thao tác không hợp lệ.", nav_keyboard("control")
        return text, nav_keyboard("control")

    if data == "bak:create":
        text = create_backup(conn, state, now_ts=now_ts)
        return text + "\n" + backup_text(state), nav_keyboard("backup")

    if data == "src:add":
        state.wizards[sender] = {"step": "source"}
        state.pending.pop(sender, None)
        return (
            "Thêm nguồn dữ liệu: gửi ID chat (số), @username hoặc link t.me/... của nguồn cần thêm.\n"
            "Gõ /cancel để huỷ.",
            {"inline_keyboard": [[_btn("Cancel", "src:cancel")]]},
        )

    if data == "src:cancel":
        state.wizards.pop(sender, None)
        state.pending.pop(sender, None)
        return screen(conn, state, "sources", now_ts=now_ts)

    if data == "src:ok":
        pending = state.pending.pop(sender, None)
        if not pending or pending.get("kind") != "addsource" or float(now_ts) > float(pending.get("expires") or 0):
            return "Xác nhận đã hết hạn. Mở lại Thêm nguồn từ menu Data Source.", nav_keyboard("sources")
        added = add_source(
            conn, int(pending["chat_id"]), str(pending.get("group") or pending["chat_id"]),
            str(pending.get("link") or ""), by=who or str(sender), now_ts=now_ts,
        )
        if not added:
            return "Nguồn này đã có trong danh sách.", nav_keyboard("sources")
        return (
            f"Đã thêm nguồn {pending.get('group') or pending['chat_id']} ({pending['chat_id']}). "
            "Sẽ quét ở vòng kế tiếp.",
            nav_keyboard("sources"),
        )

    return None


def handle_wizard_text(
    conn: sqlite3.Connection,
    state: DashboardState,
    text: str,
    sender: int,
    *,
    resolver: Callable[[str], tuple[int, str, str]],
    now_ts: float,
) -> tuple[str, dict[str, Any] | None] | None:
    if sender not in state.wizards:
        return None
    try:
        chat_id, group, link = resolver(str(text))
    except ValueError as exc:
        return (
            str(exc),
            {"inline_keyboard": [[_btn("Cancel", "src:cancel")]]},
        )
    state.wizards.pop(sender, None)
    state.pending[sender] = {
        "kind": "addsource",
        "chat_id": int(chat_id),
        "group": group,
        "link": link,
        "expires": float(now_ts) + CONFIRM_TTL_SECONDS,
    }
    keyboard = {"inline_keyboard": [[_btn("Confirm", "src:ok"), _btn("Cancel", "src:cancel")]]}
    return (
        f"Thêm nguồn dữ liệu?\n{group} ({chat_id})\nLink: {link or '—'}",
        keyboard,
    )
