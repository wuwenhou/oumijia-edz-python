"""Cloudflare Worker admin client + Telegram license screens (edz-lite bot).

Extends the existing edz-lite BotFather control bot with a "Bản quyền"
section: aggregate Cloudflare status and licence-key management (list /
create / revoke / restore / extend) through the Worker admin API.

Safety rules (keep):
- Authorization is the existing edz-lite control whitelist (control group
  plus group admins / EDZ_LITE_CONTROL_ADMIN_IDS, verified in control.py
  before any callback or wizard text reaches this module).
- The bot talks to the Worker with the narrow BOT_TOKEN secret from the
  server environment (OUMIJIA_BOT_TOKEN, falling back to OUMIJIA_ADMIN_TOKEN).
  Tokens are never logged, persisted in this module, or shown in chat.
- A newly created license key plaintext is shown exactly once in the
  confirmation message so the admin can copy it; it is never written to the
  audit log or any file. The admin can delete that message from the bot.
- Mutations (create/revoke/restore/extend) require a second confirmation
  bound to the initiating admin and expire after 120 seconds.
- This module never touches the local SQLite pipeline, held/source/partial
  files, or any server state. Reads/writes go only to the Worker HTTPS API.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
import unicodedata
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

TZ = dt.timezone(dt.timedelta(hours=7))
DEFAULT_WORKER_URL = "https://oumijia-edz-catalog.vuvanhau2k3.workers.dev"
CONFIRM_TTL_SECONDS = 120
LICENSE_PAGE_SIZE = 5
EXPIRING_DAYS = 14

_ERROR_MESSAGES = {
    "unauthorized": "Worker từ chối quyền truy cập (401, token bot không đúng hoặc chưa cấu hình).",
    "invalid_days": "Số ngày không hợp lệ (1–3650).",
    "invalid_label": "Tên khách hàng không hợp lệ.",
    "invalid_expires_at": "Thời hạn key không hợp lệ.",
    "key_not_found": "Không tìm thấy license key.",
    "key_revoked": "Key đã bị thu hồi; hãy khôi phục trước khi gia hạn.",
    "not_found": "Không tìm thấy API trên Worker.",
    "catalog_unavailable": "Không đọc được danh mục EDZ trên R2.",
    "r2_list_failed": "Không đọc được dung lượng cache trên R2.",
    "server_not_configured": "Worker chưa được cấu hình đầy đủ (thiếu secret).",
    "invalid_key": "License key không hợp lệ, đã hết hạn hoặc đã bị khoá.",
}


class CloudflareError(RuntimeError):
    """Safe, user-facing Worker error. Never carries tokens or raw replies."""


class ManagerError(RuntimeError):
    """Safe, user-facing wizard/confirmation error."""


def _default_opener(url, headers, data, timeout):
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


class CloudflareClient:
    def __init__(self, base_url, token, *, timeout=15, clock=time.time, opener=None):
        self.base_url = str(base_url or "").rstrip("/")
        self.token = str(token or "").strip()
        self.timeout = timeout
        self.clock = clock
        self.opener = opener or _default_opener

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        base_url = (env.get("OUMIJIA_WORKER_URL") or DEFAULT_WORKER_URL).strip()
        token = (env.get("OUMIJIA_BOT_TOKEN") or env.get("OUMIJIA_ADMIN_TOKEN") or "").strip()
        return cls(base_url, token)

    @property
    def configured(self):
        return bool(self.base_url and self.token)

    def _call(self, method, path, payload=None):
        if not self.base_url:
            raise CloudflareError("Chưa cấu hình OUMIJIA_WORKER_URL trên server.")
        data = None
        # Explicit User-Agent: Cloudflare edge returns 403 for the default
        # Python-urllib UA from this server (verified 2027-01-01).
        headers = {"Accept": "application/json", "User-Agent": "OumijiaControlBot/1.0"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            status, raw = self.opener(self.base_url + path, headers, data, self.timeout)
        except CloudflareError:
            raise
        except Exception:
            raise CloudflareError("Không kết nối được Worker OUMIJIA. Vui lòng thử lại sau.") from None
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            raise CloudflareError("Worker trả về dữ liệu không hợp lệ.") from None
        if status >= 400 or not isinstance(body, dict):
            code = body.get("error") if isinstance(body, dict) else None
            message = _ERROR_MESSAGES.get(code)
            if message is None:
                message = f"Worker trả lỗi HTTP {status}" + (f" ({code})." if code else ".")
            raise CloudflareError(message)
        return body

    def health(self):
        return self._call("GET", "/api/v1/health")

    def status(self):
        return self._call("GET", "/api/v1/admin/status")

    def list_keys(self):
        body = self._call("GET", "/api/v1/admin/keys")
        keys = body.get("keys")
        return keys if isinstance(keys, list) else []

    def create_key(self, label, days):
        expires_at = int(self.clock()) + int(days) * 24 * 60 * 60
        return self._call("POST", "/api/v1/admin/keys", {"label": label, "expires_at": expires_at})

    def key_action(self, key_id, action):
        if action not in ("revoke", "restore"):
            raise CloudflareError("Thao tác key không hợp lệ.")
        return self._call("POST", f"/api/v1/admin/keys/{key_id}/{action}", {})

    def extend_key(self, key_id, days):
        return self._call("POST", f"/api/v1/admin/keys/{key_id}/extend", {"days": int(days)})


def fmt_int(n):
    return f"{int(n or 0):,}".replace(",", ".")


def fmt_bytes(n):
    value = float(n or 0)
    if value >= 1024 ** 3:
        return f"{value / 1024 ** 3:.2f} GiB"
    if value >= 1024 ** 2:
        return f"{value / 1024 ** 2:.1f} MiB"
    if value >= 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{int(value)} B"


def fmt_ts(ts):
    if not ts:
        return "Không hạn"
    return dt.datetime.fromtimestamp(int(ts), TZ).strftime("%d/%m/%Y %H:%M")


def days_left(expires_at, now):
    if not expires_at:
        return None
    return int((int(expires_at) - int(now)) // 86400)


def key_state(key, now):
    if key.get("status") == "revoked":
        return "Đã thu hồi"
    if key.get("expires_at") and int(key["expires_at"]) <= int(now):
        return "Hết hạn"
    return "Đang hoạt động"


def key_label(key):
    label = str(key.get("label") or "").strip()
    return label or key.get("key_id") or "(không tên)"


def status_text(st, now):
    keys = st.get("keys") or {}
    by_status = keys.get("by_status") or {}
    parts = st.get("parts") or {}
    parts_by_status = parts.get("by_status") or {}
    catalog = st.get("catalog") or {}
    cache = st.get("r2_cache") or {}
    lines = [
        "⚙️ OUMIJIA EDZ • BẢN QUYỀN (Cloudflare)",
        f"🕒 {fmt_ts(now)} (UTC+7)",
        "━━━━━━━━━━━━━━━━━━━━",
        f"Worker: {st.get('version') or '?'} • {'OK' if st.get('ok') else 'LỖI'}",
    ]
    if catalog.get("published"):
        lines.append(
            f"Catalog: {fmt_int(catalog.get('total_parts'))} part | {catalog.get('shard_count') or '?'} shard | "
            f"cập nhật {fmt_ts(catalog.get('generated_at'))}"
        )
    elif catalog.get("published") is False:
        lines.append("Catalog: chưa phát hành")
    else:
        lines.append("Catalog: không đọc được (xem trạng thái Worker)")
    if cache.get("bytes") is not None:
        limit = cache.get("limit_bytes") or 0
        pct = (100 * cache["bytes"] / limit) if limit else 0
        lines.append(
            f"Cache EDZ (R2): {fmt_bytes(cache.get('bytes'))} / {fmt_bytes(limit)} ({pct:.1f}%) | "
            f"{fmt_int(cache.get('objects'))} file"
        )
    else:
        lines.append("Cache EDZ (R2): không đọc được")
    lines += [
        f"Demand chờ: {fmt_int(parts.get('demand_pending'))} part | Sẵn sàng: {fmt_int(parts_by_status.get('available'))} | "
        f"Chờ tải: {fmt_int(parts_by_status.get('pending'))}",
        f"🔑 Key đang hoạt động: {fmt_int(by_status.get('active'))} | Đã thu hồi: {fmt_int(by_status.get('revoked'))} | "
        f"Hết hạn: {fmt_int(keys.get('expired_active'))} | Sắp hết hạn {EXPIRING_DAYS} ngày: {fmt_int(len(keys.get('expiring_soon') or []))}",
    ]
    return "\n".join(lines)


def alerts_from_status(st, now):
    cache = st.get("r2_cache") or {}
    keys = st.get("keys") or {}
    parts = st.get("parts") or {}
    alerts = []
    if cache.get("bytes") is not None and cache.get("limit_bytes"):
        pct = 100 * cache["bytes"] / cache["limit_bytes"]
        if pct >= 80:
            alerts.append(
                f"Cache R2 EDZ đạt {pct:.1f}% ({fmt_bytes(cache.get('bytes'))}/{fmt_bytes(cache.get('limit_bytes'))}). "
                "Worker sẽ purge toàn bộ cache khi chạm ngưỡng."
            )
    soon7 = [item for item in (keys.get("expiring_soon") or []) if (item.get("days_left") or 99) <= 7]
    if soon7:
        alerts.append(f"Có {len(soon7)} key hết hạn trong 7 ngày.")
    if keys.get("expired_active"):
        alerts.append(f"Có {fmt_int(keys.get('expired_active'))} key đã hết hạn nhưng còn trạng thái active.")
    if int(parts.get("demand_pending") or 0) >= 50:
        alerts.append(f"Demand EDZ chờ xử lý đang cao: {fmt_int(parts.get('demand_pending'))} part.")
    return alerts


def _btn(label, data):
    return {"text": label, "callback_data": "lic:" + data}


def _cmd_btn(label, command):
    return {"text": label, "callback_data": "cmd:" + command}


def _kb(rows):
    return {"inline_keyboard": rows}


def _back_rows():
    return [
        [_btn("License", "home"), _cmd_btn("Status", "status")],
    ]


def _normalize_search(text):
    value = unicodedata.normalize("NFD", str(text or ""))
    value = value.replace("đ", "d").replace("Đ", "D")
    value = "".join(c for c in value if unicodedata.category(c) != "Mn")
    return " ".join(value.casefold().split())


def _check_data(data):
    if len(("lic:" + data).encode("utf-8")) > 64:
        raise ManagerError("Tham số nút quá dài.")
    return data


class LicenseManager:
    """Stateful screen/wizard logic. All network calls are synchronous;
    callers (ControlUI) run them with asyncio.to_thread."""

    def __init__(self, client, *, clock=time.time, audit=None, confirm_ttl=CONFIRM_TTL_SECONDS):
        self.client = client
        self.clock = clock
        self.audit = audit
        self.confirm_ttl = confirm_ttl
        self.wizards = {}
        self.pending = {}

    # -- audit -----------------------------------------------------------------
    def _audit(self, sender, action, key_id=None, label=None, days=None, result="ok"):
        event = {
            "ts": int(self.clock()),
            "sender": int(sender) if isinstance(sender, int) else None,
            "action": action,
            "key_id": key_id,
            "label": label,
            "days": days,
            "result": result,
        }
        if self.audit is not None:
            self.audit(event)
            return
        path = os.getenv("OUMIJIA_BOT_AUDIT_LOG", "").strip()
        if path:
            try:
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            except OSError:
                log.exception("Không ghi được nhật ký quản trị key")

    def _require_client(self):
        if self.client is None or not getattr(self.client, "configured", False):
            raise CloudflareError(
                "Chưa cấu hình token bot trên server (OUMIJIA_BOT_TOKEN trong edz.env)."
            )

    # -- screens ---------------------------------------------------------------
    def overview(self):
        self._require_client()
        st = self.client.status()
        keyboard = _kb([
            [_btn("List Keys", _check_data("list:0")), _btn("New Key", "new")],
            [_btn("Search Key", "search"), _btn("Expiring Soon", "exp")],
            [_btn("Refresh", "home"), _cmd_btn("Status", "status")],
        ])
        return status_text(st, int(self.clock())), keyboard

    def list_keys(self, page=0):
        self._require_client()
        keys = self.client.list_keys()
        now = int(self.clock())
        page = max(0, int(page or 0))
        total_pages = max(1, (len(keys) + LICENSE_PAGE_SIZE - 1) // LICENSE_PAGE_SIZE)
        page = min(page, total_pages - 1)
        chunk = keys[page * LICENSE_PAGE_SIZE:(page + 1) * LICENSE_PAGE_SIZE]
        lines = [
            "🔑 DANH SÁCH LICENSE KEY",
            f"🕒 {fmt_ts(now)} (UTC+7) • Trang {page + 1}/{total_pages} • Tổng {fmt_int(len(keys))} key",
            "━━━━━━━━━━━━━━━━━━━━",
        ]
        rows = []
        for key in chunk:
            lines.append(
                f"{key_label(key)} — {key_state(key, now)} • Hạn: {fmt_ts(key.get('expires_at'))} • {key.get('key_id')}"
            )
            rows.append([_btn(f"{key_label(key)[:28]} • {key_state(key, now)}", _check_data("key:" + str(key.get("key_id"))))])
        if not chunk:
            lines.append("Chưa có license key nào.")
        nav = []
        if page > 0:
            nav.append(_btn("Prev", f"list:{page - 1}"))
        nav.append(_btn(f"Page {page + 1}/{total_pages}", f"list:{page}"))
        if page < total_pages - 1:
            nav.append(_btn("Next", f"list:{page + 1}"))
        rows.append(nav)
        rows.append([_btn("New Key", "new"), _btn("Refresh", f"list:{page}")])
        rows += _back_rows()
        return "\n".join(lines)[:3500], _kb(rows)

    def detail(self, key_id):
        self._require_client()
        key = self._find_key(key_id)
        now = int(self.clock())
        left = days_left(key.get("expires_at"), now)
        lines = [
            "🔑 CHI TIẾT LICENSE KEY",
            "━━━━━━━━━━━━━━━━━━━━",
            f"Khách hàng: {key_label(key)}",
            f"Key ID: {key.get('key_id')}",
            f"Trạng thái: {key_state(key, now)}",
            f"Hạn: {fmt_ts(key.get('expires_at'))}" + (f" (còn {left} ngày)" if left is not None and left >= 0 else ""),
            f"Tạo: {fmt_ts(key.get('created_at'))} | Dùng gần nhất: {fmt_ts(key.get('last_used_at'))}",
            f"Thu hồi lúc: {fmt_ts(key.get('revoked_at'))}" if key.get("revoked_at") else "Thu hồi lúc: —",
            "Key thô không hiển thị lại ở đây.",
        ]
        rows = []
        if key.get("status") == "revoked":
            rows.append([_btn("Restore Key", _check_data("rs:" + str(key_id)))])
        else:
            rows.append([_btn("Revoke Key", _check_data("rv:" + str(key_id)))])
            rows.append([
                _btn("Extend 30 Days", _check_data("e30:" + str(key_id))),
                _btn("Extend 365 Days", _check_data("e365:" + str(key_id))),
            ])
        rows.append([_btn("Back to List", "list:0"), _btn("Refresh", _check_data("key:" + str(key_id)))])
        rows += _back_rows()
        return "\n".join(lines), _kb(rows)

    def expiring(self):
        self._require_client()
        st = self.client.status()
        items = (st.get("keys") or {}).get("expiring_soon") or []
        now = int(self.clock())
        lines = [
            f"⏳ KEY SẮP HẾT HẠN ({EXPIRING_DAYS} ngày tới)",
            f"🕒 {fmt_ts(now)} (UTC+7)",
            "━━━━━━━━━━━━━━━━━━━━",
        ]
        rows = []
        for item in items:
            lines.append(f"{item.get('label') or item.get('key_id')} — hết hạn {fmt_ts(item.get('expires_at'))} (còn {item.get('days_left')} ngày) • {item.get('key_id')}")
            rows.append([_btn(f"{str(item.get('label') or item.get('key_id'))[:28]} • còn {item.get('days_left')} ngày", _check_data("key:" + str(item.get("key_id"))))])
        if not items:
            lines.append("Không có key nào hết hạn trong 14 ngày tới.")
        rows.append([_btn("License", "home"), _cmd_btn("Status", "status")])
        return "\n".join(lines)[:3500], _kb(rows)

    def start_search(self, sender):
        self._require_client()
        self.wizards[sender] = {"step": "search"}
        self.pending.pop(sender, None)
        return (
            "Tìm license key: nhập tên khách hàng (gõ không dấu cũng được) "
            "hoặc mã key_id rồi gửi.\nGõ /cancel để huỷ.",
            _kb([[_btn("Cancel", "cancel")]]),
        )

    def search_keys(self, query):
        self._require_client()
        normalized = _normalize_search(query)
        now = int(self.clock())
        matches = []
        if normalized:
            for key in self.client.list_keys():
                haystacks = (
                    _normalize_search(key_label(key)),
                    _normalize_search(str(key.get("key_id") or "")),
                )
                if any(normalized in haystack for haystack in haystacks):
                    matches.append(key)
        lines = [
            "🔍 KẾT QUẢ TÌM LICENSE KEY",
            f"Từ khóa: {str(query).strip()}",
            f"🕒 {fmt_ts(now)} (UTC+7)",
            "━━━━━━━━━━━━━━━━━━━━",
            f"Tìm thấy {fmt_int(len(matches))} key",
        ]
        rows = []
        for key in matches[:10]:
            lines.append(
                f"{key_label(key)} — {key_state(key, now)} • Hạn: {fmt_ts(key.get('expires_at'))} • {key.get('key_id')}"
            )
            rows.append([_btn(f"{key_label(key)[:28]} • {key_state(key, now)}", _check_data("key:" + str(key.get("key_id"))))])
        if not matches:
            lines.append("Không tìm thấy khách nào khớp từ khóa này.")
        elif len(matches) > 10:
            lines.append("Chỉ hiển thị 10 kết quả đầu — gõ từ khóa hẹp hơn để lọc tiếp.")
        rows.append([_btn("Search Key", "search"), _btn("List Keys", "list:0")])
        rows += _back_rows()
        return "\n".join(lines)[:3500], _kb(rows)

    def alerts(self):
        if self.client is None or not getattr(self.client, "configured", False):
            return []
        return alerts_from_status(self.client.status(), int(self.clock()))

    # -- create wizard -----------------------------------------------------------
    def wizard_active(self, sender):
        return sender in self.wizards

    def start_create(self, sender):
        self._require_client()
        self.wizards[sender] = {"step": "label"}
        self.pending.pop(sender, None)
        return (
            "➕ TẠO LICENSE KEY MỚI\n\nBước 1/2: Nhập tên khách hàng (hoặc mã nhận diện) rồi gửi.\n"
            "Ví dụ: Khách A — 5 máy\nGõ /cancel để huỷ.",
            _kb([[_btn("Cancel", "cancel")]]),
        )

    def cancel(self, sender):
        self.wizards.pop(sender, None)
        self.pending.pop(sender, None)
        return "Đã huỷ thao tác đang chờ.", _kb([[_btn("License", "home")]])

    def wizard_text(self, sender, text):
        state = self.wizards.get(sender)
        if state is None:
            return None
        value = " ".join("\\n".join(str(text).splitlines()).split())
        value = "".join(c if c.isprintable() else " " for c in value).strip()
        if state["step"] == "search":
            self.wizards.pop(sender, None)
            return self.search_keys(value)
        if state["step"] == "label":
            if not (1 <= len(value) <= 64):
                return "Tên khách hàng không hợp lệ (1–64 ký tự). Nhập lại hoặc gõ /cancel:", _kb([[_btn("Cancel", "cancel")]])
            state["label"] = value
            state["step"] = "days"
            return (
                f"Bước 2/2: Chọn thời hạn cho “{value}”.",
                _kb([
                    [_btn("30 Days", "d30"), _btn("90 Days", "d90")],
                    [_btn("365 Days", "d365"), _btn("Custom Days", "dc")],
                    [_btn("Cancel", "cancel")],
                ]),
            )
        if state["step"] == "days_custom":
            try:
                days = int(value)
            except ValueError:
                days = 0
            if not (1 <= days <= 3650):
                return "Số ngày không hợp lệ (1–3650). Nhập lại hoặc gõ /cancel:", _kb([[_btn("Cancel", "cancel")]])
            return self._ask_create(sender, state["label"], days)
        return None

    def choose_days(self, sender, days):
        state = self.wizards.get(sender)
        if state is None or state["step"] != "days":
            raise ManagerError("Chưa bắt đầu tạo key. Bấm “Tạo key mới” trước.")
        return self._ask_create(sender, state["label"], int(days))

    def choose_custom_days(self, sender):
        state = self.wizards.get(sender)
        if state is None or state["step"] != "days":
            raise ManagerError("Chưa bắt đầu tạo key. Bấm “Tạo key mới” trước.")
        state["step"] = "days_custom"
        return "Nhập số ngày hiệu lực (1–3650) rồi gửi, hoặc gõ /cancel:", _kb([[_btn("Cancel", "cancel")]])

    def _ask_create(self, sender, label, days):
        self.wizards.pop(sender, None)
        self.pending[sender] = {
            "kind": "create", "label": label, "days": int(days),
            "expires": int(self.clock()) + self.confirm_ttl,
        }
        return (
            f"Xác nhận tạo license key?\nKhách hàng: {label}\nThời hạn: {int(days)} ngày\n\n"
            "Key thô chỉ hiện đúng 1 lần sau khi xác nhận.",
            _kb([[_btn("Confirm", "ok"), _btn("Cancel", "cancel")]]),
        )

    # -- confirmed actions ---------------------------------------------------------
    def ask_action(self, sender, action, key_id, days=None):
        self._require_client()
        if action not in ("revoke", "restore", "extend"):
            raise ManagerError("Thao tác không hợp lệ.")
        try:
            label = key_label(self._find_key(key_id))
        except Exception:
            label = key_id
        self.pending[sender] = {
            "kind": action, "key_id": key_id, "label": label,
            "days": int(days) if days else None,
            "expires": int(self.clock()) + self.confirm_ttl,
        }
        verb = {"revoke": "Thu hồi", "restore": "Khôi phục", "extend": "Gia hạn"}[action]
        extra = f" thêm {int(days)} ngày" if action == "extend" else ""
        return (
            f"Xác nhận {verb} key?\nKhách hàng: {label}\nKey ID: {key_id}{extra}\n\n"
            "Thao tác có hiệu lực ngay với mọi phiên đang dùng key này.",
            _kb([[_btn("Confirm", "ok"), _btn("Cancel", "cancel")]]),
        )

    def confirm(self, sender):
        self._require_client()
        pending = self.pending.get(sender)
        if pending is None:
            raise ManagerError("Không có thao tác đang chờ xác nhận.")
        if int(self.clock()) > int(pending.get("expires") or 0):
            self.pending.pop(sender, None)
            raise ManagerError("Xác nhận đã hết hạn. Mở lại thao tác từ menu Bản quyền.")
        self.pending.pop(sender, None)
        kind = pending["kind"]
        if kind == "create":
            created = self.client.create_key(pending["label"], pending["days"])
            self._audit(sender, "create", created.get("key_id"), pending["label"], pending["days"], "ok")
            raw = created.get("license_key") or ""
            text = (
                "✅ ĐÃ TẠO LICENSE KEY\n\n"
                f"Khách hàng: {pending['label']}\nThời hạn: {pending['days']} ngày\n"
                f"Key ID: {created.get('key_id')}\n\n"
                f"License key (chỉ hiện 1 lần, hãy sao chép ngay):\n`{raw}`\n\n"
                "Sau khi sao chép, bấm “Xoá tin chứa key” để bot xoá tin nhắn này."
            )
            return text, _kb([
                [_btn("Delete This Message", "del")],
                [_btn("List Keys", "list:0"), _btn("License", "home")],
            ])
        if kind == "extend":
            updated = self.client.extend_key(pending["key_id"], pending["days"])
            self._audit(sender, "extend", pending["key_id"], pending.get("label"), pending.get("days"), "ok")
            return self._result_screen("Đã gia hạn key", updated)
        updated = self.client.key_action(pending["key_id"], kind)
        self._audit(sender, kind, pending["key_id"], pending.get("label"), None, "ok")
        verb = "Đã thu hồi key" if kind == "revoke" else "Đã khôi phục key"
        return self._result_screen(verb, updated)

    def _result_screen(self, title, key):
        now = int(self.clock())
        text = (
            f"✅ {title}\nKhách hàng: {key_label(key)}\nKey ID: {key.get('key_id')}\n"
            f"Trạng thái: {key_state(key, now)} • Hạn: {fmt_ts(key.get('expires_at'))}"
        )
        return text, _kb([
            [_btn("Key Detail", _check_data("key:" + str(key.get("key_id"))))],
            [_btn("License", "home"), _cmd_btn("Status", "status")],
        ])

    def _find_key(self, key_id):
        for key in self.client.list_keys():
            if key.get("key_id") == key_id:
                return key
        raise CloudflareError("Không tìm thấy license key trên Worker.")
