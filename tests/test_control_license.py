"""Offline tests for the Cloudflare license section in the edz-lite control bot.

Uses a fake in-process Worker transport: no network, no Telegram, no secrets.
"""
from __future__ import annotations

import json
from urllib.parse import urlparse

from edz_lite import constants as C
from edz_lite.cloudflare_admin import CloudflareClient, LicenseManager
from edz_lite.control import ControlConfig, poll_once
from edz_lite_helpers import FIXED_NOW_TS, open_db

TOKEN = "123456789:AAFakeTokenValueForTests_0123456789"
BOT_TOKEN = "test-bot-token-do-not-leak"
CHAT = C.CONTROL_CHAT_ID
ADMIN_ID = 1001
NOW = FIXED_NOW_TS


class FakeWorker:
    """Minimal in-memory reimplementation of the Worker admin endpoints."""

    def __init__(self):
        self.keys = []
        self.requests = []
        self.counter = 0

    def __call__(self, url, headers, data, timeout):
        path = urlparse(url).path
        payload = json.loads(data.decode("utf-8")) if data else {}
        self.requests.append((path, headers, payload))
        if headers.get("Authorization") != "Bearer " + BOT_TOKEN:
            return 401, json.dumps({"error": "unauthorized"}).encode()
        if path == "/api/v1/admin/status":
            by_status = {}
            for key in self.keys:
                by_status[key["status"]] = by_status.get(key["status"], 0) + 1
            body = {
                "ok": True, "version": "0.3.2", "time": NOW,
                "keys": {"by_status": by_status, "expired_active": 0, "expiring_soon": []},
                "parts": {"by_status": {"available": 2, "pending": 3}, "demand_pending": 1},
                "catalog": {"published": True, "total_parts": 436746, "generated_at": NOW - 3600, "shard_count": 256},
                "r2_cache": {"objects": 4, "bytes": 837088, "limit_bytes": 8 * 1024 ** 3},
            }
            return 200, json.dumps(body).encode()
        if path == "/api/v1/admin/keys" and data is None:
            return 200, json.dumps({"keys": [self._public(k) for k in self.keys]}).encode()
        if path == "/api/v1/admin/keys":
            self.counter += 1
            record = {
                "key_id": f"k_{self.counter:016x}",
                "label": payload.get("label") or "",
                "status": "active",
                "created_at": NOW,
                "expires_at": payload.get("expires_at"),
                "revoked_at": None,
                "last_used_at": None,
                "_raw": "OUM-TEST-TEST-TEST-%04d" % self.counter,
            }
            self.keys.append(record)
            return 201, json.dumps(self._public(record, raw=True)).encode()
        parts = path.split("/")
        if len(parts) == 7 and parts[4] == "keys":
            key_id, action = parts[5], parts[6]
            record = next((k for k in self.keys if k["key_id"] == key_id), None)
            if record is None:
                return 404, json.dumps({"error": "key_not_found"}).encode()
            if action == "revoke":
                record["status"] = "revoked"
                record["revoked_at"] = NOW
            elif action == "restore":
                record["status"] = "active"
                record["revoked_at"] = None
            elif action == "extend":
                if record["status"] == "revoked":
                    return 409, json.dumps({"error": "key_revoked"}).encode()
                record["expires_at"] = max(NOW, record.get("expires_at") or NOW) + int(payload.get("days") or 0) * 86400
            else:
                return 404, json.dumps({"error": "not_found"}).encode()
            return 200, json.dumps(self._public(record)).encode()
        return 404, json.dumps({"error": "not_found"}).encode()

    def _public(self, record, raw=False):
        out = {k: record[k] for k in ("key_id", "label", "status", "created_at", "expires_at", "revoked_at", "last_used_at")}
        if raw:
            out["license_key"] = record["_raw"]
        return out


class Fakes:
    def __init__(self, updates=None, members=None):
        self.updates = list(updates or [])
        self.members = dict(members or {})
        self.replies = []  # (chat_id, text, reply_to, reply_markup)
        self.answers = []  # (callback_id, text)
        self.deleted = []  # (chat_id, message_id)

    def get_updates(self, token, offset, poll_timeout=25):
        return list(self.updates)

    def send(self, token, chat_id, text, reply_to_message_id=None, reply_markup=None):
        self.replies.append((chat_id, text, reply_to_message_id, reply_markup))
        return {"ok": True, "message_id": 900 + len(self.replies)}

    def member(self, token, chat_id, user_id):
        return self.members.get(user_id, {"status": "member"})

    def me(self, token):
        return {"id": 777, "username": "EdzControlBot"}

    def answer(self, token, callback_id, text=""):
        self.answers.append((callback_id, text))
        return {"ok": True}

    def delete(self, token, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        return {"ok": True}


def make_cfg():
    return ControlConfig(
        token=TOKEN, chat_id=CHAT, admin_ids=frozenset({ADMIN_ID}),
        enabled=True, poll_timeout=25,
    )


def make_manager(audit=None):
    fake = FakeWorker()
    client = CloudflareClient("https://worker.test", BOT_TOKEN, clock=lambda: NOW, opener=fake)
    return LicenseManager(client, clock=lambda: NOW, audit=audit), fake


def msg_update(update_id, text, user_id=ADMIN_ID, message_id=50):
    return {
        "update_id": update_id,
        "message": {
            "message_id": message_id,
            "chat": {"id": CHAT, "type": "supergroup"},
            "from": {"id": user_id, "username": "admin", "is_bot": False},
            "text": text,
        },
    }


def cb_update(update_id, data, user_id=ADMIN_ID, message_id=60):
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "from": {"id": user_id, "username": "admin", "is_bot": False},
            "message": {
                "message_id": message_id,
                "chat": {"id": CHAT, "type": "supergroup"},
            },
            "data": data,
        },
    }


def run_poll(conn, fakes, manager, updates):
    fakes.updates = updates
    return poll_once(
        conn, make_cfg(),
        now_fn=lambda: NOW,
        get_updates_fn=fakes.get_updates,
        send_fn=fakes.send,
        get_member_fn=fakes.member,
        get_me_fn=fakes.me,
        license_manager=manager,
        answer_fn=fakes.answer,
        delete_fn=fakes.delete,
    )


def test_license_command_replies_with_keyboard(tmp_path):
    conn = open_db(tmp_path)
    manager, _fake = make_manager()
    fakes = Fakes()
    counts = run_poll(conn, fakes, manager, [msg_update(1, "/license")])
    assert counts["handled"] >= 1
    assert fakes.replies, "expected a reply"
    _chat, text, _reply_to, markup = fakes.replies[-1]
    assert "436.746" in text
    assert markup is not None
    callbacks = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
    assert "lic:list:0" in callbacks
    assert "lic:new" in callbacks


def test_license_callback_home_and_offset_advances(tmp_path):
    from edz_lite import db as dbm

    conn = open_db(tmp_path)
    manager, _fake = make_manager()
    fakes = Fakes()
    counts = run_poll(conn, fakes, manager, [cb_update(7, "lic:home")])
    assert counts["handled"] >= 1
    assert fakes.answers and fakes.answers[0][0] == "cb7"
    assert dbm.meta_get(conn, "control.update_offset") == "8"


def test_callback_denied_for_non_admin_member(tmp_path):
    conn = open_db(tmp_path)
    manager, _fake = make_manager()
    fakes = Fakes(members={2002: {"status": "member"}})
    counts = run_poll(conn, fakes, manager, [cb_update(3, "lic:home", user_id=2002)])
    assert counts["denied"] >= 1
    assert not fakes.replies or all("436.746" not in text for _c, text, _r, _m in fakes.replies)
    assert fakes.answers and "quản trị viên" in fakes.answers[0][1]


def test_create_wizard_by_callback_and_text_and_confirm(tmp_path):
    audit_events = []
    conn = open_db(tmp_path)
    manager, fake = make_manager(audit=audit_events.append)
    fakes = Fakes()

    run_poll(conn, fakes, manager, [cb_update(11, "lic:new", message_id=60)])
    assert "tên khách" in fakes.replies[-1][1].lower()

    run_poll(conn, fakes, manager, [msg_update(12, "Khách Kiểm Thử", message_id=61)])
    assert "Bước 2/2" in fakes.replies[-1][1]

    run_poll(conn, fakes, manager, [cb_update(13, "lic:d30", message_id=62)])
    assert "Xác nhận tạo" in fakes.replies[-1][1]

    run_poll(conn, fakes, manager, [cb_update(14, "lic:ok", message_id=63)])
    text, markup = fakes.replies[-1][1], fakes.replies[-1][3]
    assert "OUM-TEST-TEST-TEST-0001" in text
    callbacks = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
    assert "lic:del" in callbacks
    assert len(fake.keys) == 1
    assert "OUM-TEST" not in json.dumps(audit_events, ensure_ascii=False)
    assert BOT_TOKEN not in json.dumps(audit_events, ensure_ascii=False)


def test_delete_key_message_callback(tmp_path):
    conn = open_db(tmp_path)
    manager, _fake = make_manager()
    fakes = Fakes()
    run_poll(conn, fakes, manager, [cb_update(21, "lic:del", message_id=77)])
    assert fakes.deleted == [(CHAT, 77)]
    assert "Đã xoá" in fakes.replies[-1][1]


def test_license_without_manager_reports_not_configured(tmp_path):
    conn = open_db(tmp_path)
    fakes = Fakes()
    counts = poll_once(
        conn, make_cfg(), now_fn=lambda: NOW,
        get_updates_fn=fakes.get_updates, send_fn=fakes.send,
        get_member_fn=fakes.member, get_me_fn=fakes.me,
        license_manager=None,
    )
    # No updates queued in this call path; /license handled via execute below.
    from edz_lite.control import execute_command

    text = execute_command(conn, "license", "", user_id=ADMIN_ID, now_ts=NOW, license_manager=None)
    assert isinstance(text, str)
    assert "OUMIJIA_BOT_TOKEN" in text
    assert counts["updates"] == 0


def test_search_by_name_without_accents(tmp_path):
    conn = open_db(tmp_path)
    manager, fake = make_manager()
    manager.client.create_key("Công ty ABC", 90)
    manager.client.create_key("Khách B", 30)
    fakes = Fakes()
    run_poll(conn, fakes, manager, [cb_update(41, "lic:search", message_id=90)])
    assert "Tìm license key" in fakes.replies[-1][1]
    run_poll(conn, fakes, manager, [msg_update(42, "cong ty", message_id=91)])
    text = fakes.replies[-1][1]
    assert "Công ty ABC" in text
    assert "Khách B" not in text


def test_client_sends_explicit_user_agent(tmp_path):
    # Cloudflare edge returns HTTP 403 for the default Python-urllib UA
    # from the server (verified 2027-01-01); the client must send its own.
    manager, fake = make_manager()
    manager.client.status()
    _path, headers, _payload = fake.requests[-1]
    assert headers.get("User-Agent", "").startswith("OumijiaControlBot/")


def test_days_buttons_map_to_exact_days(tmp_path):
    conn = open_db(tmp_path)
    manager, _fake = make_manager()
    fakes = Fakes()
    cases = [(51, "lic:d365", "365 ngày"), (61, "lic:d90", "90 ngày"), (71, "lic:d30", "30 ngày")]
    for base, data, expected in cases:
        run_poll(conn, fakes, manager, [cb_update(base, "lic:new", message_id=base + 10)])
        run_poll(conn, fakes, manager, [msg_update(base + 1, "Khách Ngày", message_id=base + 11)])
        run_poll(conn, fakes, manager, [cb_update(base + 2, data, message_id=base + 12)])
        assert expected in fakes.replies[-1][1], (data, fakes.replies[-1][1])
        run_poll(conn, fakes, manager, [cb_update(base + 3, "lic:cancel", message_id=base + 13)])
