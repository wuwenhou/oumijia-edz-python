"""Two-way operator control from the Telegram control group (Bot API only).

Commands are accepted only from the configured control group and only from
group administrators/creator (verified with ``getChatMember``) or user IDs in
``EDZ_LITE_CONTROL_ADMIN_IDS``.  Every command is audited in the internal
``events`` table and the update offset is persisted in ``meta`` so restarts do
not replay old commands.

Supported commands:
  /pause [reason]  set the cooperative operator-pause flag
  /resume          clear the operator-pause flag
  /scan            schedule an immediate source scan at the next unit boundary
  /status          concise read-only status
  /help            command list
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import __version__
from . import constants as C
from . import control_dashboard as dash
from . import db as dbm
from . import planner
from .cloudflare_admin import CloudflareClient, CloudflareError, LicenseManager, ManagerError
from .notify import (
    NotifyError,
    answer_callback_query,
    bot_api_call,
    delete_bot_message,
    get_chat_member,
    get_updates,
    redact_secrets,
    send_bot_message,
    truncate,
)

ANONYMOUS_ADMIN_ID = 1087968824  # Telegram fixed id for anonymous group admins
COMMAND_NAMES = (
    "pause", "resume", "scan", "status", "help", "start", "menu",
    "license", "keys", "newkey", "expiring", "cancel", "search", "addsource",
)
LICENSE_NOT_CONFIGURED = (
    "⚠️ Chưa cấu hình OUMIJIA_BOT_TOKEN cho module Bản quyền trên server. "
    "Thêm token vào env của container edz-lite rồi khởi động lại bot."
)


def _env_bool(value: str | None, default: bool) -> bool:
    if value is None or not str(value).strip():
        return default
    return str(value).strip().lower() not in ("0", "false", "no", "off", "disabled")


@dataclass
class ControlConfig:
    token: str | None
    chat_id: int
    admin_ids: frozenset[int] = frozenset()
    enabled: bool = True
    poll_timeout: int = 25

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.token and self.chat_id is not None)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "ControlConfig":
        env = dict(os.environ if env is None else env)
        token = ""
        for key in (
            "EDZ_LITE_CONTROL_TOKEN", "EDZ_LITE_NOTIFY_TOKEN",
            "TG_SENDER_4_TOKEN", "TG_SENDER_1_TOKEN",
        ):
            value = (env.get(key) or "").strip()
            if value:
                token = value
                break
        chat_raw = (env.get("EDZ_LITE_CONTROL_CHAT_ID") or "").strip()
        if not chat_raw:
            chat_raw = (env.get("EDZ_LITE_NOTIFY_CHAT_ID") or "").strip()
        try:
            chat_id = int(chat_raw) if chat_raw else int(C.CONTROL_CHAT_ID)
        except ValueError:
            chat_id = int(C.CONTROL_CHAT_ID)
        admin_ids: set[int] = set()
        for chunk in (env.get("EDZ_LITE_CONTROL_ADMIN_IDS") or "").replace(";", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                admin_ids.add(int(chunk))
            except ValueError:
                continue
        try:
            poll_timeout = max(0, int(env.get("EDZ_LITE_CONTROL_POLL_TIMEOUT", "25")))
        except ValueError:
            poll_timeout = 25
        return cls(
            token=token or None,
            chat_id=chat_id,
            admin_ids=frozenset(admin_ids),
            enabled=_env_bool(env.get("EDZ_LITE_CONTROL_ENABLED"), True),
            poll_timeout=poll_timeout,
        )

    def safe_summary(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "enabled": bool(self.enabled),
            "token_configured": bool(self.token),
            "chat_configured": self.chat_id is not None,
            "explicit_admin_ids": len(self.admin_ids),
        }


# ----------------------------------------------------------------------
# State helpers (used by cmd_run boundary hook and status)
# ----------------------------------------------------------------------
def is_operator_paused(conn: sqlite3.Connection) -> bool:
    try:
        return (dbm.meta_get(conn, "control.paused") or "0") == "1"
    except sqlite3.Error:
        return False


def operator_pause_info(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "paused": is_operator_paused(conn),
        "by": dbm.meta_get(conn, "control.paused_by"),
        "at": dbm.meta_get(conn, "control.paused_at"),
        "reason": dbm.meta_get(conn, "control.paused_reason"),
        "resumed_by": dbm.meta_get(conn, "control.resumed_by"),
        "resumed_at": dbm.meta_get(conn, "control.resumed_at"),
    }


def set_operator_pause(
    conn: sqlite3.Connection,
    paused: bool,
    *,
    by: str,
    reason: str = "",
    now_ts: float | None = None,
) -> None:
    now = float(now_ts if now_ts is not None else time.time())
    now_text = dbm.utc_now_str(now)
    with dbm.transaction(conn):
        dbm.meta_set(conn, "control.paused", "1" if paused else "0")
        if paused:
            dbm.meta_set(conn, "control.paused_by", by[:120])
            dbm.meta_set(conn, "control.paused_at", now_text)
            dbm.meta_set(conn, "control.paused_reason", (reason or "")[:500])
            dbm.log_event(
                conn, "control.pause", detail={"by": by[:120], "reason": (reason or "")[:500]},
                now_ts=now,
            )
        else:
            dbm.meta_set(conn, "control.resumed_by", by[:120])
            dbm.meta_set(conn, "control.resumed_at", now_text)
            dbm.log_event(conn, "control.resume", detail={"by": by[:120]}, now_ts=now)


def request_scan(conn: sqlite3.Connection, *, by: str, now_ts: float | None = None) -> int:
    """Make every source chat due for scanning, and flag the runner to yield."""
    now = float(now_ts if now_ts is not None else time.time())
    with dbm.transaction(conn):
        dbm.seed_scan_state(conn, next_scan_at=now)
        cur = conn.execute("UPDATE scan_state SET next_scan_at=?", (now,))
        count = int(cur.rowcount or 0)
        dbm.meta_set(conn, "control.scan_pending", "1")
        dbm.meta_set(conn, "control.scan_requested_by", by[:120])
        dbm.meta_set(conn, "control.scan_requested_at", dbm.utc_now_str(now))
        dbm.log_event(
            conn, "control.scan", detail={"by": by[:120], "chats": count}, now_ts=now
        )
    return count


def clear_scan_pending(conn: sqlite3.Connection, *, now_ts: float | None = None) -> None:
    """Clear the explicit /scan yield flag once a scan actually ran."""
    if (dbm.meta_get(conn, "control.scan_pending") or "0") != "1":
        return
    with dbm.transaction(conn):
        dbm.meta_set(conn, "control.scan_pending", "0")
        dbm.log_event(
            conn, "control.scan_cleared", now_ts=now_ts if now_ts is not None else time.time()
        )


def scan_is_pending(conn: sqlite3.Connection) -> bool:
    try:
        return (dbm.meta_get(conn, "control.scan_pending") or "0") == "1"
    except sqlite3.Error:
        return False


def scan_due(conn: sqlite3.Connection, now_ts: float | None = None) -> bool:
    now = float(now_ts if now_ts is not None else time.time())
    row = conn.execute(
        "SELECT 1 FROM scan_state WHERE next_scan_at IS NULL OR next_scan_at <= ? LIMIT 1",
        (now,),
    ).fetchone()
    return row is not None


# ----------------------------------------------------------------------
# Command parsing / execution
# ----------------------------------------------------------------------
def parse_command(text: str) -> tuple[str, str, str] | None:
    """Return (command, args, target_username) or None if not a command."""
    raw = (text or "").strip()
    if not raw.startswith("/") or len(raw) < 2:
        return None
    first, _, rest = raw.partition(" ")
    token = first[1:]
    target = ""
    if "@" in token:
        token, _, target = token.partition("@")
    command = token.strip().lower()
    if not command:
        return None
    return command, rest.strip(), target.strip()


def _status_text(conn: sqlite3.Connection) -> str:
    queue = planner.queue_summary(conn)
    by_status = queue.get("by_status", {})
    total = int(queue.get("total_units", 0))
    done = int(by_status.get(C.UNIT_DONE, 0)) + int(by_status.get(C.UNIT_SKIPPED, 0))
    counts = dbm.table_counts(conn)
    dup_row = conn.execute("SELECT COUNT(*) FROM duplicate_parts").fetchone()
    parts = {
        row["status"]: int(row["n"])
        for row in conn.execute("SELECT status, COUNT(*) AS n FROM output_parts GROUP BY status")
    }
    notif: dict[str, int] = {}
    try:
        notif = {
            row["state"]: int(row["n"])
            for row in conn.execute("SELECT state, COUNT(*) AS n FROM notifications GROUP BY state")
        }
    except sqlite3.Error:
        pass
    paused_units = int(by_status.get(C.UNIT_PAUSED, 0))
    pause = operator_pause_info(conn)
    if pause["paused"]:
        control_line = f"Điều hành: ĐANG TẠM DỪNG (bởi {pause['by'] or '?'} lúc {pause['at'] or '?'})"
        if pause.get("reason"):
            control_line += f" — {pause['reason']}"
    else:
        control_line = "Điều hành: đang chạy bình thường"
    last_scan = None
    try:
        scans = conn.execute(
            "SELECT MAX(last_scan_at) AS last, MIN(next_scan_at) AS next FROM scan_state"
        ).fetchone()
        if scans is not None:
            last_scan = scans["last"]
    except sqlite3.Error:
        pass
    lines = [
        f"📊 edz-lite {__version__}",
        f"Hàng đợi: {done}/{total} unit xong · {int(by_status.get(C.UNIT_PENDING, 0))} chờ · "
        f"{paused_units} tạm dừng · {int(by_status.get(C.UNIT_RETRY_WAIT, 0))} chờ thử lại · "
        f"{int(by_status.get(C.UNIT_IN_PROGRESS, 0))} đang chạy",
        f"Đã đăng: {counts['uploads']} · Trùng: {int(dup_row[0] if dup_row else 0)} · "
        f"Lỗi: {counts['errors']}",
        "Part: " + (", ".join(f"{k}={v}" for k, v in sorted(parts.items())) or "—"),
        control_line,
        f"Paused unit do lỗi: {paused_units}",
        f"Thông báo: chờ={notif.get('pending', 0)} · đã gửi={notif.get('sent', 0)} · "
        f"lỗi={notif.get('failed', 0)}",
        f"Quét gần nhất (UTC): {last_scan or '—'}",
    ]
    return truncate("\n".join(lines), 3500)


HELP_TEXT = (
    "🤖 Lệnh điều khiển edz-lite (chỉ admin nhóm):\n"
    "/pause [lý do] — tạm dừng sau khi unit hiện tại hoàn tất\n"
    "/resume — bỏ tạm dừng điều hành\n"
    "/scan — quét ngay 3 kênh nguồn ở ranh giới unit kế tiếp\n"
    "/status — xem trạng thái hàng đợi, lỗi, đĩa, thông báo\n"
    "/license — 🔑 Bản quyền Cloudflare: trạng thái, key sắp hết hạn, cấp key mới\n"
    "/keys — danh sách license key\n"
    "/newkey — tạo license key mới cho khách\n"
    "/search — tìm khách hàng theo tên hoặc mã key\n"
    "/addsource <ID/link> — thêm nguồn dữ liệu mới\n"
    "/expiring — key hết hạn trong 14 ngày\n"
    "/cancel — huỷ thao tác tạo/xác nhận key đang chờ"
)


def _resolve_source_input(token: str, text: str) -> tuple[int, str, str]:
    """Resolve a user-supplied source reference to (chat_id, group, link)."""
    raw = str(text or "").strip()

    def _info(value):
        try:
            chat = bot_api_call(token, "getChat", {"chat_id": str(value)}, timeout=10.0)
        except Exception:
            return None
        return chat if isinstance(chat, dict) and chat.get("id") else None

    def _pack(chat: dict) -> tuple[int, str, str]:
        cid = int(chat["id"])
        title = str(chat.get("title") or chat.get("username") or cid)
        username = str(chat.get("username") or "")
        link = f"https://t.me/{username}" if username else ""
        return cid, title, link

    chat_id: int
    result: tuple[int, str, str] | None = None
    if re.fullmatch(r"-?\d{5,20}", raw):
        chat_id = int(raw)
        chat = _info(chat_id)
        result = _pack(chat) if chat else (chat_id, str(chat_id), "")
    elif m := re.fullmatch(r"https://t\.me/c/(\d+)/\d+", raw):
        chat_id = int("-100" + m.group(1))
        chat = _info(chat_id)
        result = _pack(chat) if chat else (chat_id, str(chat_id), "")
    elif m := re.fullmatch(r"https://t\.me/([A-Za-z][A-Za-z0-9_]{3,31})", raw) or re.fullmatch(
        r"@([A-Za-z][A-Za-z0-9_]{3,31})", raw
    ):
        chat = _info("@" + m.group(1))
        if chat is None:
            raise ValueError(
                "Không phân giải được link/username này. Bot phải là thành viên của kênh/nhóm đó, "
                "hoặc gửi ID chat dạng số (ví dụ -1001234567890)."
            )
        result = _pack(chat)
    else:
        raise ValueError(
            "Định dạng nguồn không hợp lệ. Gửi ID chat dạng số, @username hoặc link https://t.me/..."
        )
    chat_id = result[0]
    if chat_id in (int(C.CONTROL_CHAT_ID), int(C.DEST_CHAT_ID)):
        raise ValueError("Không thể thêm nhóm điều khiển/kênh đích làm nguồn dữ liệu.")
    return result


def execute_command(
    conn: sqlite3.Connection,
    command: str,
    args: str,
    *,
    user_id: int,
    username: str = "",
    now_ts: float | None = None,
    license_manager: LicenseManager | None = None,
    dashboard_state: dash.DashboardState | None = None,
    source_resolver: Callable[[str], tuple[int, str, str]] | None = None,
) -> str | tuple[str, dict | None]:
    now = float(now_ts if now_ts is not None else time.time())
    who = f"@{username}" if username else str(user_id)
    if command == "pause":
        reason = args.strip()[:300]
        set_operator_pause(conn, True, by=who, reason=reason, now_ts=now)
        paused_units = int(
            conn.execute(
                "SELECT COUNT(*) FROM units WHERE status=?", (C.UNIT_PAUSED,)
            ).fetchone()[0]
        )
        text = "⏸ Đã bật tạm dừng điều hành."
        if reason:
            text += f"\nLý do: {reason}"
        text += (
            "\nUnit hiện tại (nếu có) sẽ hoàn tất rồi pipeline dừng ở ranh giới unit kế tiếp."
        )
        if paused_units:
            text += f"\nLưu ý: còn {paused_units} unit đang paused do lỗi (cần xử lý riêng)."
        return text
    if command == "resume":
        if not is_operator_paused(conn):
            paused_units = int(
                conn.execute(
                    "SELECT COUNT(*) FROM units WHERE status=?", (C.UNIT_PAUSED,)
                ).fetchone()[0]
            )
            text = "▶️ Pipeline không ở trạng thái tạm dừng điều hành."
            if paused_units:
                text += (
                    f"\nCòn {paused_units} unit paused do lỗi — cần resolve-part/retry-paused riêng."
                )
            return text
        set_operator_pause(conn, False, by=who, now_ts=now)
        paused_units = int(
            conn.execute(
                "SELECT COUNT(*) FROM units WHERE status=?", (C.UNIT_PAUSED,)
            ).fetchone()[0]
        )
        text = "▶️ Đã bỏ tạm dừng điều hành. Pipeline sẽ chạy tiếp trong vài giây."
        if paused_units:
            text += (
                f"\nLưu ý: còn {paused_units} unit paused do lỗi — không tự động thử lại."
            )
        return text
    if command == "scan":
        count = request_scan(conn, by=who, now_ts=now)
        return (
            f"🔎 Đã yêu cầu quét {count} kênh nguồn.\n"
            "Quét sẽ chạy ngay sau khi unit hiện tại kết thúc (hoặc ở vòng kế tiếp nếu đang rảnh)."
        )
    if command == "status":
        return _status_text(conn)
    if command in ("start", "menu"):
        if dashboard_state is not None:
            return dash.home_screen(conn, dashboard_state, now_ts=now)
        return HELP_TEXT
    if command == "addsource":
        if dashboard_state is None or source_resolver is None:
            return "⚠️ Chưa khởi động đầy đủ để thêm nguồn. Vui lòng thử lại sau."
        try:
            chat_id, group, link = source_resolver(args)
        except ValueError as exc:
            return str(exc)
        dashboard_state.pending[user_id] = {
            "kind": "addsource",
            "chat_id": int(chat_id),
            "group": group,
            "link": link,
            "expires": float(now) + dash.CONFIRM_TTL_SECONDS,
        }
        return (
            f"Thêm nguồn dữ liệu?\n{group} ({chat_id})\nLink: {link or '—'}",
            {"inline_keyboard": [[
                {"text": "Confirm", "callback_data": "src:ok"},
                {"text": "Cancel", "callback_data": "src:cancel"},
            ]]},
        )
    if command in ("license", "keys", "newkey", "expiring", "cancel", "search"):
        if license_manager is None or not getattr(license_manager, "client", None) or not license_manager.client.configured:
            return LICENSE_NOT_CONFIGURED
        if command == "license":
            return license_manager.overview()
        if command == "keys":
            return license_manager.list_keys(0)
        if command == "newkey":
            return license_manager.start_create(user_id)
        if command == "search":
            return license_manager.start_search(user_id)
        if command == "expiring":
            return license_manager.expiring()
        return license_manager.cancel(user_id)
    return HELP_TEXT


def _sender_label(user: dict[str, Any], user_id: int) -> str:
    username = str(user.get("username") or "")
    if username:
        return "@" + username
    name = " ".join(
        part for part in (str(user.get("first_name") or ""), str(user.get("last_name") or "")) if part
    ).strip()
    return f"{name} ({user_id})" if name else str(user_id)


def poll_once(
    conn: sqlite3.Connection,
    cfg: ControlConfig,
    *,
    now_fn: Callable[[], float] = time.time,
    get_updates_fn: Callable[..., list[dict[str, Any]]] | None = None,
    send_fn: Callable[..., dict[str, Any]] | None = None,
    get_member_fn: Callable[[str, int, int], dict[str, Any]] | None = None,
    get_me_fn: Callable[[str], dict[str, Any]] | None = None,
    member_cache: dict[int, tuple[str, float]] | None = None,
    bot_username: str | None = None,
    license_manager: LicenseManager | None = None,
    answer_fn: Callable[..., dict[str, Any]] | None = None,
    delete_fn: Callable[..., dict[str, Any]] | None = None,
    dashboard_state: dash.DashboardState | None = None,
) -> dict[str, int]:
    counts = {"updates": 0, "handled": 0, "replies": 0, "ignored": 0, "denied": 0}
    if not cfg.configured:
        return counts
    if get_updates_fn is None:
        get_updates_fn = lambda token, offset, poll_timeout=25: get_updates(  # noqa: E731
            token, offset, poll_timeout=poll_timeout
        )
    if send_fn is None:
        send_fn = lambda token, chat_id, text, reply_to_message_id=None, reply_markup=None: send_bot_message(  # noqa: E731
            token, chat_id, text, reply_to_message_id=reply_to_message_id, reply_markup=reply_markup
        )
    if get_member_fn is None:
        get_member_fn = lambda token, chat_id, user_id: get_chat_member(  # noqa: E731
            token, chat_id, user_id
        )
    if get_me_fn is None:
        get_me_fn = lambda token: bot_api_call(token, "getMe", {}, timeout=10.0)  # noqa: E731
    if answer_fn is None:
        answer_fn = lambda token, callback_id, text="": answer_callback_query(  # noqa: E731
            token, callback_id, text
        )
    if delete_fn is None:
        delete_fn = lambda token, chat_id, message_id: delete_bot_message(  # noqa: E731
            token, chat_id, message_id
        )
    if member_cache is None:
        member_cache = {}

    raw_offset = dbm.meta_get(conn, "control.update_offset")
    try:
        offset = int(raw_offset) if raw_offset else 0
    except ValueError:
        offset = 0
    updates = get_updates_fn(cfg.token, offset, poll_timeout=cfg.poll_timeout)
    counts["updates"] = len(updates)

    if not bot_username:
        needs_username = False
        for update in updates:
            if not isinstance(update, dict):
                continue
            msg = update.get("message")
            if not isinstance(msg, dict):
                continue
            text = str(msg.get("text") or "").strip()
            if text.startswith("/") and "@" in text.split(None, 1)[0]:
                needs_username = True
                break
        if needs_username:
            try:
                me = get_me_fn(cfg.token)
                if isinstance(me, dict):
                    bot_username = str(me.get("username") or "")
            except Exception:
                bot_username = ""
    bot_username = (bot_username or "").lstrip("@").lower()

    for update in updates:
        if not isinstance(update, dict):
            continue
        try:
            update_id = int(update.get("update_id"))
        except (TypeError, ValueError):
            continue
        try:
            counts_inner = _handle_update(
                conn, cfg, update, bot_username=bot_username,
                now_fn=now_fn, send_fn=send_fn, get_member_fn=get_member_fn,
                member_cache=member_cache, license_manager=license_manager,
                answer_fn=answer_fn, delete_fn=delete_fn,
                dashboard_state=dashboard_state,
            )
            for key, value in counts_inner.items():
                counts[key] += value
        except Exception:
            counts["ignored"] += 1
        finally:
            with dbm.transaction(conn):
                dbm.meta_set(conn, "control.update_offset", str(update_id + 1))

    # Cloudflare license alerts: at most every 5 minutes, sent only when the
    # signature changes. Any failure here must never break polling.
    if license_manager is not None:
        try:
            now_s = float(now_fn())
            if now_s >= float(getattr(license_manager, "_next_alert_check", 0.0)):
                license_manager._next_alert_check = now_s + 300.0
                found = license_manager.alerts()
                signature = "\n".join(found)
                if found and signature != getattr(license_manager, "_alert_signature", ""):
                    license_manager._alert_signature = signature
                    try:
                        send_fn(
                            cfg.token, cfg.chat_id,
                            "🔑 CẢNH BÁO BẢN QUYỀN\n" + "\n".join(found),
                        )
                        counts["replies"] += 1
                    except Exception:
                        pass
                elif not found:
                    license_manager._alert_signature = ""
        except Exception:
            pass
    return counts


def _is_authorized(
    cfg: ControlConfig,
    user_id: int,
    is_anonymous_admin: bool,
    member_cache: dict[int, tuple[str, float]],
    get_member_fn: Callable[[str, int, int], dict[str, Any]],
    now_ts: float,
) -> bool:
    if is_anonymous_admin or user_id in cfg.admin_ids:
        return True
    cached = member_cache.get(user_id)
    if cached is not None and cached[1] > now_ts:
        return cached[0] in ("creator", "administrator")
    try:
        member = get_member_fn(cfg.token, int(cfg.chat_id), user_id)
        status = str(member.get("status") or "")
    except Exception:
        status = ""
    # Fail closed when Telegram cannot confirm admin membership.
    member_cache[user_id] = (status, now_ts + 60.0)
    return status in ("creator", "administrator")


def _handle_callback_query(
    conn: sqlite3.Connection,
    cfg: ControlConfig,
    callback: dict[str, Any],
    *,
    now_fn: Callable[[], float],
    send_fn: Callable[..., dict[str, Any]],
    answer_fn: Callable[..., dict[str, Any]] | None,
    delete_fn: Callable[..., dict[str, Any]] | None,
    get_member_fn: Callable[[str, int, int], dict[str, Any]],
    member_cache: dict[int, tuple[str, float]],
    license_manager: LicenseManager | None,
    dashboard_state: dash.DashboardState | None = None,
) -> dict[str, int]:
    counts = {"handled": 0, "replies": 0, "ignored": 0, "denied": 0}

    def _answer(text: str = "") -> None:
        if answer_fn is None:
            return
        try:
            answer_fn(cfg.token, str(callback.get("id") or ""), text)
        except Exception:
            pass

    message = callback.get("message") if isinstance(callback.get("message"), dict) else {}
    chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    try:
        chat_id = int(chat.get("id"))
    except (TypeError, ValueError):
        chat_id = 0
    sender = callback.get("from") if isinstance(callback.get("from"), dict) else {}
    try:
        user_id = int(sender.get("id"))
    except (TypeError, ValueError):
        user_id = 0
    data = str(callback.get("data") or "")
    if chat_id != int(cfg.chat_id) or not user_id or len(data.encode("utf-8")) > 64:
        _answer("")
        counts["ignored"] += 1
        return counts
    if sender.get("is_bot") and user_id != ANONYMOUS_ADMIN_ID:
        _answer("")
        counts["ignored"] += 1
        return counts

    now_ts = float(now_fn())
    message_id = message.get("message_id")
    reply_to = int(message_id) if isinstance(message_id, int) else None

    def _reply(text: str, reply_markup: dict[str, Any] | None = None) -> None:
        try:
            if reply_markup is not None:
                try:
                    send_fn(cfg.token, cfg.chat_id, text,
                            reply_to_message_id=reply_to, reply_markup=reply_markup)
                except TypeError:
                    send_fn(cfg.token, cfg.chat_id, text, reply_to_message_id=reply_to)
            else:
                send_fn(cfg.token, cfg.chat_id, text, reply_to_message_id=reply_to)
            counts["replies"] += 1
        except Exception:
            pass

    authorized = _is_authorized(cfg, user_id, False, member_cache, get_member_fn, now_ts)
    if not authorized:
        counts["denied"] += 1
        _answer("⛔ Chỉ quản trị viên nhóm điều hành mới dùng được nút này.")
        return counts
    _answer("")

    if data.startswith(("nav:", "ctl:", "bak:", "src:")):
        if dashboard_state is None:
            _reply("⚠️ Bot chưa khởi động đầy đủ. Vui lòng thử lại sau.")
            counts["handled"] += 1
            return counts
        try:
            dash_out = dash.handle_callback(
                conn, dashboard_state, data, user_id, now_ts=now_ts,
                who=str(sender.get("username") or user_id),
            )
        except Exception:
            _reply("⚠️ Đã xảy ra lỗi khi xử lý thao tác; vui lòng thử lại sau.")
            counts["handled"] += 1
            return counts
        if dash_out is None:
            counts["ignored"] += 1
            return counts
        counts["handled"] += 1
        _reply(dash_out[0], reply_markup=dash_out[1])
        return counts

    if data == "lic:del":
        try:
            if delete_fn is None or reply_to is None:
                raise NotifyError("Không xoá được tin nhắn")
            delete_fn(cfg.token, cfg.chat_id, reply_to)
        except Exception:
            _reply("Bot không xoá được tin nhắn này (có thể đã quá hạn xoá). "
                   "Hãy tự xoá tin chứa key trong Telegram.")
            counts["handled"] += 1
            return counts
        _reply("Đã xoá tin chứa license key.",
               reply_markup={"inline_keyboard": [[{"text": "License", "callback_data": "lic:home"}]]})
        counts["handled"] += 1
        return counts

    if license_manager is None and data.startswith("lic:"):
        _reply(LICENSE_NOT_CONFIGURED)
        counts["handled"] += 1
        return counts

    try:
        out: tuple[str, dict | None] | None = None
        if data == "lic:home":
            out = license_manager.overview()  # type: ignore[union-attr]
        elif data == "lic:new":
            out = license_manager.start_create(user_id)  # type: ignore[union-attr]
        elif data == "lic:cancel":
            out = license_manager.cancel(user_id)  # type: ignore[union-attr]
        elif data == "lic:ok":
            out = license_manager.confirm(user_id)  # type: ignore[union-attr]
        elif data == "lic:exp":
            out = license_manager.expiring()  # type: ignore[union-attr]
        elif data == "lic:search":
            out = license_manager.start_search(user_id)  # type: ignore[union-attr]
        elif data.startswith("lic:list:"):
            out = license_manager.list_keys(max(0, int(data[9:] or 0)))  # type: ignore[union-attr]
        elif data.startswith("lic:key:"):
            out = license_manager.detail(data[8:])  # type: ignore[union-attr]
        elif data.startswith("lic:rv:"):
            out = license_manager.ask_action(user_id, "revoke", data[7:])  # type: ignore[union-attr]
        elif data.startswith("lic:rs:"):
            out = license_manager.ask_action(user_id, "restore", data[7:])  # type: ignore[union-attr]
        elif data.startswith("lic:e30:"):
            out = license_manager.ask_action(user_id, "extend", data[8:], 30)  # type: ignore[union-attr]
        elif data.startswith("lic:e365:"):
            out = license_manager.ask_action(user_id, "extend", data[9:], 365)  # type: ignore[union-attr]
        elif data in ("lic:d30", "lic:d90", "lic:d365"):
            _days = {"lic:d30": 30, "lic:d90": 90, "lic:d365": 365}[data]
            out = license_manager.choose_days(user_id, _days)  # type: ignore[union-attr]
        elif data == "lic:dc":
            out = license_manager.choose_custom_days(user_id)  # type: ignore[union-attr]
        elif data == "cmd:status":
            out = (execute_command(conn, "status", "", user_id=user_id, now_ts=now_ts,
                                   license_manager=license_manager), None)
        elif data == "cmd:help":
            out = (HELP_TEXT, None)
        else:
            counts["ignored"] += 1
            return counts
    except (CloudflareError, ManagerError) as exc:
        _reply("⚠️ " + str(exc)[:300])
        counts["handled"] += 1
        return counts
    except Exception:
        _reply("⚠️ Đã xảy ra lỗi khi xử lý Bản quyền; vui lòng thử lại sau.")
        counts["handled"] += 1
        return counts
    counts["handled"] += 1
    if out:
        _reply(out[0], reply_markup=out[1])
    return counts


def _handle_update(
    conn: sqlite3.Connection,
    cfg: ControlConfig,
    update: dict[str, Any],
    *,
    bot_username: str,
    now_fn: Callable[[], float],
    send_fn: Callable[..., dict[str, Any]],
    get_member_fn: Callable[[str, int, int], dict[str, Any]],
    member_cache: dict[int, tuple[str, float]],
    license_manager: LicenseManager | None = None,
    answer_fn: Callable[..., dict[str, Any]] | None = None,
    delete_fn: Callable[..., dict[str, Any]] | None = None,
    dashboard_state: dash.DashboardState | None = None,
) -> dict[str, int]:
    counts = {"handled": 0, "replies": 0, "ignored": 0, "denied": 0}
    callback = update.get("callback_query")
    if isinstance(callback, dict):
        return _handle_callback_query(
            conn, cfg, callback, now_fn=now_fn, send_fn=send_fn,
            answer_fn=answer_fn, delete_fn=delete_fn,
            get_member_fn=get_member_fn, member_cache=member_cache,
            license_manager=license_manager, dashboard_state=dashboard_state,
        )
    message = update.get("message")
    if not isinstance(message, dict):
        counts["ignored"] += 1
        return counts
    chat = message.get("chat") or {}
    try:
        chat_id = int(chat.get("id"))
    except (TypeError, ValueError):
        counts["ignored"] += 1
        return counts
    if chat_id != int(cfg.chat_id):
        counts["ignored"] += 1
        return counts
    sender = message.get("from") or {}
    try:
        user_id = int(sender.get("id"))
    except (TypeError, ValueError):
        counts["ignored"] += 1
        return counts
    is_anonymous_admin = bool(
        (sender.get("is_bot") and user_id == ANONYMOUS_ADMIN_ID)
        or ((message.get("sender_chat") or {}).get("id") == chat_id and user_id == ANONYMOUS_ADMIN_ID)
    )
    if sender.get("is_bot") and not is_anonymous_admin:
        counts["ignored"] += 1
        return counts
    message_id = message.get("message_id")
    reply_to = int(message_id) if isinstance(message_id, int) else None

    def _reply(text: str, reply_markup: dict[str, Any] | None = None) -> None:
        try:
            if reply_markup is not None:
                try:
                    send_fn(cfg.token, cfg.chat_id, text,
                            reply_to_message_id=reply_to, reply_markup=reply_markup)
                except TypeError:
                    send_fn(cfg.token, cfg.chat_id, text, reply_to_message_id=reply_to)
            else:
                send_fn(cfg.token, cfg.chat_id, text, reply_to_message_id=reply_to)
            counts["replies"] += 1
        except Exception:
            pass

    parsed = parse_command(str(message.get("text") or ""))
    if parsed is None:
        # Plain-text wizard input for the license create flow (only for the
        # admin who started it; re-authorized here before consuming).
        if license_manager is not None and license_manager.wizard_active(user_id):
            now_ts = float(now_fn())
            if _is_authorized(cfg, user_id, is_anonymous_admin, member_cache, get_member_fn, now_ts):
                try:
                    out = license_manager.wizard_text(user_id, str(message.get("text") or ""))
                except (CloudflareError, ManagerError) as exc:
                    counts["handled"] += 1
                    _reply("⚠️ " + str(exc)[:300])
                    return counts
                except Exception:
                    counts["ignored"] += 1
                    _reply("⚠️ Đã xảy ra lỗi khi xử lý Bản quyền; vui lòng thử lại sau.")
                    return counts
                if out:
                    counts["handled"] += 1
                    _reply(out[0], reply_markup=out[1])
                    return counts
        if dashboard_state is not None and dashboard_state.wizard_active(user_id):
            now_ts = float(now_fn())
            if _is_authorized(cfg, user_id, is_anonymous_admin, member_cache, get_member_fn, now_ts):
                try:
                    out = dash.handle_wizard_text(
                        conn, dashboard_state, str(message.get("text") or ""), user_id,
                        resolver=lambda t: _resolve_source_input(cfg.token, t),
                        now_ts=now_ts,
                    )
                except Exception:
                    counts["ignored"] += 1
                    _reply("⚠️ Đã xảy ra lỗi khi xử lý Nguồn dữ liệu; vui lòng thử lại sau.")
                    return counts
                if out:
                    counts["handled"] += 1
                    _reply(out[0], reply_markup=out[1])
                    return counts
        counts["ignored"] += 1
        return counts
    command, args, target = parsed
    if command not in COMMAND_NAMES:
        counts["ignored"] += 1
        return counts
    if target and bot_username and target.lower() != bot_username:
        counts["ignored"] += 1
        return counts

    now_ts = float(now_fn())
    authorized = _is_authorized(cfg, user_id, is_anonymous_admin, member_cache, get_member_fn, now_ts)

    if not authorized:
        counts["denied"] += 1
        _reply("⛔ Chỉ quản trị viên nhóm điều hành mới được dùng lệnh này.")
        return counts

    username = str(sender.get("username") or "")
    try:
        reply_text = execute_command(
            conn, command, args, user_id=user_id, username=username, now_ts=now_ts,
            license_manager=license_manager, dashboard_state=dashboard_state,
            source_resolver=lambda t: _resolve_source_input(cfg.token, t),
        )
    except Exception:
        counts["ignored"] += 1
        _reply("⚠️ Lỗi khi xử lý lệnh; xem log container edz-lite.")
        return counts
    counts["handled"] += 1
    if isinstance(reply_text, tuple):
        _reply(reply_text[0], reply_markup=reply_text[1])
    else:
        _reply(reply_text)
    return counts


def run_control_loop(
    conn: sqlite3.Connection,
    cfg: ControlConfig,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    cache: dict[int, tuple[str, float]] = {}
    bot_username: str | None = None

    def _audit_license(event: dict[str, Any]) -> None:
        try:
            dbm.log_event(conn, "control.license", detail=event)
        except Exception:
            pass

    license_manager = LicenseManager(CloudflareClient.from_env(), audit=_audit_license)
    dashboard_state = dash.DashboardState()
    while True:
        try:
            counts = poll_once(
                conn, cfg, member_cache=cache, bot_username=bot_username,
                license_manager=license_manager, dashboard_state=dashboard_state,
            )
            if counts["updates"]:
                print(
                    json.dumps({"control_poll": counts}, ensure_ascii=False),
                    flush=True,
                )
            if counts["updates"] == 0:
                # Long-poll timeout already elapsed; brief pause protects the API.
                sleep_fn(0.5)
        except NotifyError as exc:
            safe = redact_secrets(str(exc), [cfg.token] if cfg.token else None)
            print(f"[control-bot] {safe}", flush=True)
            sleep_fn(10.0 if "409" in safe or "terminated by other" in safe else 3.0)
        except KeyboardInterrupt:
            return
        except Exception as exc:
            safe = redact_secrets(f"{type(exc).__name__}: {exc}", [cfg.token] if cfg.token else None)
            print(f"[control-bot] {safe}", flush=True)
            sleep_fn(5.0)
