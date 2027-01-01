"""Offline tests for the 6-button Telegram dashboard in the edz-lite bot."""
from __future__ import annotations

from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite.control import ControlConfig, poll_once
from edz_lite.control_dashboard import DashboardState, home_text
from edz_lite_helpers import FIXED_NOW_TS, open_db

TOKEN = "123456789:AAFakeTokenValueForTests_0123456789"
CHAT = C.CONTROL_CHAT_ID
ADMIN_ID = 1001
NOW = FIXED_NOW_TS


class Fakes:
    def __init__(self, updates=None, members=None):
        self.updates = list(updates or [])
        self.members = dict(members or {})
        self.replies = []  # (chat_id, text, reply_to, reply_markup)
        self.answers = []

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
        return {"ok": True}


def make_cfg():
    return ControlConfig(
        token=TOKEN, chat_id=CHAT, admin_ids=frozenset({ADMIN_ID}),
        enabled=True, poll_timeout=25,
    )


def make_state(tmp_path):
    return DashboardState(
        started_at=NOW - (9 * 3600 + 30 * 60),
        clock=lambda: NOW,
        backups_dir=tmp_path / "backups",
        data_dir=tmp_path,
    )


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
            "message": {"message_id": message_id, "chat": {"id": CHAT, "type": "supergroup"}},
            "data": data,
        },
    }


def run_poll(conn, fakes, state, updates):
    fakes.updates = updates
    return poll_once(
        conn, make_cfg(), now_fn=lambda: NOW,
        get_updates_fn=fakes.get_updates, send_fn=fakes.send,
        get_member_fn=fakes.member, get_me_fn=fakes.me,
        dashboard_state=state,
        answer_fn=fakes.answer, delete_fn=fakes.delete,
    )


def callbacks_of(markup):
    return [b["callback_data"] for row in markup["inline_keyboard"] for b in row]


def test_home_text_format_and_system_lines(tmp_path):
    conn = open_db(tmp_path)
    conn.execute(
        "INSERT INTO units(unit_key, unit_order, kind, source_name, status, updated_at) "
        "VALUES('row:1', 1, 'edz', 'A.edz', 'done', '2027-01-01 00:00:00')"
    )
    conn.execute(
        "INSERT INTO units(unit_key, unit_order, kind, source_name, status, updated_at) "
        "VALUES('row:2', 2, 'edz', 'B.edz', 'pending', '2027-01-01 00:00:00')"
    )
    state = make_state(tmp_path)
    text = home_text(conn, state, now_ts=NOW)
    assert "OUMIJIA EDZ • CONTROL CENTER" in text
    assert "(9h30p)" in text
    assert "Số lượng file EDZ:" in text
    assert "File đang xử lý:" in text
    assert "Hàng đợi tải xuống: 1/2" in text
    assert "Cpu: " in text and "%" in text
    assert "Ram: " in text and "gb/" in text
    assert "Gpu: " in text
    assert "Rom: " in text and "GB" in text
    assert "(còn chờ" not in text


def test_start_opens_dashboard_with_six_buttons(tmp_path):
    conn = open_db(tmp_path)
    state = make_state(tmp_path)
    fakes = Fakes()
    counts = run_poll(conn, fakes, state, [msg_update(1, "/start")])
    assert counts["handled"] >= 1
    _chat, text, _reply_to, markup = fakes.replies[-1]
    assert "CONTROL CENTER" in text
    cbs = callbacks_of(markup)
    for expected in ("nav:control", "nav:errors", "nav:queue", "nav:backup", "nav:sources", "lic:home"):
        assert expected in cbs


def test_nav_queue_callback(tmp_path):
    conn = open_db(tmp_path)
    state = make_state(tmp_path)
    fakes = Fakes()
    counts = run_poll(conn, fakes, state, [cb_update(5, "nav:queue")])
    assert counts["handled"] >= 1
    assert "Hàng đợi" in fakes.replies[-1][1]


def test_nav_callback_denied_for_non_admin(tmp_path):
    conn = open_db(tmp_path)
    state = make_state(tmp_path)
    fakes = Fakes(members={2002: {"status": "member"}})
    counts = run_poll(conn, fakes, state, [cb_update(6, "nav:queue", user_id=2002)])
    assert counts["denied"] >= 1
    assert fakes.answers and "quản trị viên" in fakes.answers[0][1]


def test_control_pause_confirm_flow(tmp_path):
    conn = open_db(tmp_path)
    state = make_state(tmp_path)
    fakes = Fakes()
    run_poll(conn, fakes, state, [cb_update(11, "ctl:pause", message_id=61)])
    assert "ctl:ok" in callbacks_of(fakes.replies[-1][3])
    assert dbm.meta_get(conn, "control.paused") in (None, "0")
    run_poll(conn, fakes, state, [cb_update(12, "ctl:ok", message_id=62)])
    assert "Đã tạm dừng" in fakes.replies[-1][1]
    assert dbm.meta_get(conn, "control.paused") == "1"


def test_backup_create_callback(tmp_path):
    conn = open_db(tmp_path)
    state = make_state(tmp_path)
    fakes = Fakes()
    counts = run_poll(conn, fakes, state, [cb_update(21, "bak:create", message_id=71)])
    assert counts["handled"] >= 1
    assert "Đã tạo backup" in fakes.replies[-1][1]
    created = list((tmp_path / "backups").glob("*.sqlite3"))
    assert len(created) == 1


def test_add_source_wizard_flow_and_duplicate(tmp_path):
    conn = open_db(tmp_path)
    state = make_state(tmp_path)
    fakes = Fakes()
    run_poll(conn, fakes, state, [cb_update(31, "src:add", message_id=81)])
    assert "Add Source" not in fakes.replies[-1][1]
    run_poll(conn, fakes, state, [msg_update(32, "-100999888777", message_id=82)])
    assert "src:ok" in callbacks_of(fakes.replies[-1][3])
    run_poll(conn, fakes, state, [cb_update(33, "src:ok", message_id=83)])
    assert "Đã thêm nguồn" in fakes.replies[-1][1]
    row = conn.execute(
        "SELECT source_group FROM scan_state WHERE chat_id=?", (-100999888777,)
    ).fetchone()
    assert row is not None

    # Second time: duplicate is reported, no error.
    run_poll(conn, fakes, state, [cb_update(34, "src:add", message_id=84)])
    run_poll(conn, fakes, state, [msg_update(35, "-100999888777", message_id=85)])
    run_poll(conn, fakes, state, [cb_update(36, "src:ok", message_id=86)])
    assert "đã có trong danh sách" in fakes.replies[-1][1]
