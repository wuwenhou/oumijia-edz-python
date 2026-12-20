from __future__ import annotations

import json

import pytest

from edz_lite import constants as C
from edz_lite import control
from edz_lite import db as dbm
from edz_lite.control import (
    ANONYMOUS_ADMIN_ID,
    ControlConfig,
    clear_scan_pending,
    execute_command,
    is_operator_paused,
    operator_pause_info,
    parse_command,
    poll_once,
    request_scan,
    run_control_loop,
    scan_due,
    scan_is_pending,
    set_operator_pause,
)
from edz_lite.notify import NotifyError, redact_secrets
from edz_lite_helpers import FIXED_NOW_TS, insert_downloads, make_download, open_db

TOKEN = "123456789:AAFakeTokenValueForTests_0123456789"
CHAT = C.CONTROL_CHAT_ID
ADMIN_ID = 1001


class Clock:
    def __init__(self, now: float = FIXED_NOW_TS) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


def make_cfg(**overrides) -> ControlConfig:
    values = dict(token=TOKEN, chat_id=CHAT, admin_ids=frozenset({ADMIN_ID}), enabled=True, poll_timeout=25)
    values.update(overrides)
    return ControlConfig(**values)


def make_update(
    update_id: int,
    text,
    *,
    chat_id: int = CHAT,
    user_id: int = ADMIN_ID,
    username: str = "admin",
    is_bot: bool = False,
    message_id: int = 50,
    sender_chat: dict | None = None,
    include_message: bool = True,
):
    if not include_message:
        return {"update_id": update_id, "edited_message": {"text": text}}
    sender = {"id": user_id, "username": username, "is_bot": is_bot}
    message = {
        "message_id": message_id,
        "chat": {"id": chat_id, "type": "supergroup"},
        "from": sender,
        "text": text,
    }
    if sender_chat is not None:
        message["sender_chat"] = sender_chat
    return {"update_id": update_id, "message": message}


class ControlFakes:
    def __init__(self, updates=None, members=None):
        self.updates = list(updates or [])
        self.members = dict(members or {})
        self.update_calls: list[tuple[str, int, int]] = []
        self.replies: list[tuple[str, int, str, int | None]] = []
        self.member_calls: list[tuple[int, int]] = []
        self.me_calls = 0

    def get_updates(self, token, offset, poll_timeout=25):
        self.update_calls.append((token, offset, poll_timeout))
        return list(self.updates)

    def send(self, token, chat_id, text, reply_to_message_id=None):
        self.replies.append((token, chat_id, text, reply_to_message_id))
        return {"ok": True, "message_id": len(self.replies)}

    def member(self, token, chat_id, user_id):
        self.member_calls.append((chat_id, user_id))
        value = self.members.get(user_id, {"status": "member"})
        if isinstance(value, BaseException):
            raise value
        return value

    def me(self, token):
        self.me_calls += 1
        return {"id": 777, "username": "EdzControlBot"}


# ----------------------------------------------------------------------
# Config / parsing
# ----------------------------------------------------------------------
def test_control_config_from_env_fallbacks_and_safe_summary():
    empty = ControlConfig.from_env({})
    assert empty.configured is False
    assert empty.chat_id == C.CONTROL_CHAT_ID
    assert empty.token is None
    assert empty.poll_timeout == 25
    assert empty.admin_ids == frozenset()
    assert "token" not in empty.safe_summary()

    cfg = ControlConfig.from_env({
        "TG_SENDER_4_TOKEN": TOKEN,
        "EDZ_LITE_CONTROL_ADMIN_IDS": "111, 222;333,notanid",
        "EDZ_LITE_CONTROL_POLL_TIMEOUT": "10",
    })
    assert cfg.configured is True
    assert cfg.token == TOKEN
    assert cfg.chat_id == C.CONTROL_CHAT_ID
    assert cfg.admin_ids == frozenset({111, 222, 333})
    assert cfg.poll_timeout == 10
    summary = cfg.safe_summary()
    assert summary["configured"] is True
    assert summary["explicit_admin_ids"] == 3
    assert TOKEN not in str(summary)

    # Token precedence: CONTROL_TOKEN > NOTIFY_TOKEN > TG_SENDER_4 > TG_SENDER_1.
    for env, expected in [
        ({"EDZ_LITE_CONTROL_TOKEN": "1:control-token-1234567890", "EDZ_LITE_NOTIFY_TOKEN": "2:notify-token-1234567890"}, "1:control-token-1234567890"),
        ({"EDZ_LITE_NOTIFY_TOKEN": "2:notify-token-1234567890", "TG_SENDER_4_TOKEN": "3:sender4-token-1234567890"}, "2:notify-token-1234567890"),
        ({"TG_SENDER_1_TOKEN": "4:sender1-token-1234567890"}, "4:sender1-token-1234567890"),
    ]:
        assert ControlConfig.from_env(env).token == expected

    chat_fallback = ControlConfig.from_env({
        "TG_SENDER_4_TOKEN": TOKEN, "EDZ_LITE_NOTIFY_CHAT_ID": "-100555",
        "EDZ_LITE_CONTROL_CHAT_ID": "-100666",
    })
    assert chat_fallback.chat_id == -100666
    assert ControlConfig.from_env({"TG_SENDER_4_TOKEN": TOKEN, "EDZ_LITE_NOTIFY_CHAT_ID": "-100555"}).chat_id == -100555
    disabled = ControlConfig.from_env({"TG_SENDER_4_TOKEN": TOKEN, "EDZ_LITE_CONTROL_ENABLED": "0"})
    assert disabled.configured is False


def test_parse_command_variants():
    assert parse_command("/pause") == ("pause", "", "")
    assert parse_command("  /Pause@EdzControlBot bảo trì máy chủ ") == ("pause", "bảo trì máy chủ", "EdzControlBot")
    assert parse_command("/resume") == ("resume", "", "")
    assert parse_command("/scan") == ("scan", "", "")
    assert parse_command("/status") == ("status", "", "")
    assert parse_command("hello") is None
    assert parse_command("/") is None
    assert parse_command("") is None
    assert parse_command(None) is None
    assert parse_command("/ ") is None


# ----------------------------------------------------------------------
# State helpers / command execution
# ----------------------------------------------------------------------
def _insert_unit(conn, unit_key: str, status: str, *, order: int = 1, source_name: str = "Pack.7z"):
    with dbm.transaction(conn):
        conn.execute(
            "INSERT INTO units(unit_key, unit_order, kind, source_name, status, updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (unit_key, order, C.KIND_EDZ, source_name, status, dbm.utc_now_str(FIXED_NOW_TS)),
        )


def test_set_and_clear_operator_pause_logs_events_and_keeps_unit_pauses(tmp_path):
    conn = open_db(tmp_path)
    _insert_unit(conn, "row:1", C.UNIT_PAUSED)
    _insert_unit(conn, "row:2", C.UNIT_PENDING, order=2)

    assert is_operator_paused(conn) is False
    set_operator_pause(conn, True, by="@admin", reason="bảo trì", now_ts=FIXED_NOW_TS)
    assert is_operator_paused(conn) is True
    info = operator_pause_info(conn)
    assert info["paused"] is True
    assert info["by"] == "@admin"
    assert info["reason"] == "bảo trì"
    assert info["at"] == dbm.utc_now_str(FIXED_NOW_TS)
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    assert events == ["control.pause"]
    detail = json.loads(conn.execute("SELECT detail FROM events WHERE event='control.pause'").fetchone()[0])
    assert detail == {"by": "@admin", "reason": "bảo trì"}

    set_operator_pause(conn, False, by="@admin2", now_ts=FIXED_NOW_TS + 60)
    assert is_operator_paused(conn) is False
    info = operator_pause_info(conn)
    assert info["resumed_by"] == "@admin2"
    assert info["resumed_at"] == dbm.utc_now_str(FIXED_NOW_TS + 60)
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    assert events == ["control.pause", "control.resume"]
    # Unit-level paused status is untouched by the operator flag.
    statuses = {r["unit_key"]: r["status"] for r in conn.execute("SELECT unit_key, status FROM units")}
    assert statuses == {"row:1": C.UNIT_PAUSED, "row:2": C.UNIT_PENDING}
    conn.close()


def test_request_scan_marks_all_chats_due_and_clear_scan_pending(tmp_path):
    conn = open_db(tmp_path)
    assert scan_is_pending(conn) is False
    count = request_scan(conn, by="@admin", now_ts=FIXED_NOW_TS)
    assert count == len(C.SOURCE_CHANNELS)
    rows = conn.execute("SELECT * FROM scan_state").fetchall()
    assert {int(r["chat_id"]) for r in rows} == {int(ch["chat_id"]) for ch in C.SOURCE_CHANNELS}
    assert all(r["next_scan_at"] == pytest.approx(FIXED_NOW_TS) for r in rows)
    assert scan_is_pending(conn) is True
    assert dbm.meta_get(conn, "control.scan_requested_by") == "@admin"
    assert scan_due(conn, FIXED_NOW_TS) is True
    assert scan_due(conn, FIXED_NOW_TS - 1) is False
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    assert events == ["control.scan"]
    detail = json.loads(conn.execute("SELECT detail FROM events WHERE event='control.scan'").fetchone()[0])
    assert detail == {"by": "@admin", "chats": len(C.SOURCE_CHANNELS)}

    clear_scan_pending(conn, now_ts=FIXED_NOW_TS + 5)
    assert scan_is_pending(conn) is False
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    assert events == ["control.scan", "control.scan_cleared"]
    # Clearing again is a no-op.
    clear_scan_pending(conn, now_ts=FIXED_NOW_TS + 10)
    assert conn.execute("SELECT COUNT(*) FROM events WHERE event='control.scan_cleared'").fetchone()[0] == 1
    conn.close()


def test_execute_command_pause_resume_scan_status_and_help(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [make_download(1, C.KIND_EDZ, "a.edz", size_bytes=10)])
    _insert_unit(conn, "row:1", C.UNIT_PAUSED)

    reply = execute_command(conn, "pause", "bảo trì định kỳ", user_id=ADMIN_ID, username="admin", now_ts=FIXED_NOW_TS)
    assert "Đã bật tạm dừng điều hành" in reply
    assert "Lý do: bảo trì định kỳ" in reply
    assert "còn 1 unit đang paused do lỗi" in reply
    assert is_operator_paused(conn) is True
    assert operator_pause_info(conn)["by"] == "@admin"

    status = execute_command(conn, "status", "", user_id=ADMIN_ID, username="admin", now_ts=FIXED_NOW_TS)
    assert "edz-lite 0.1.0" in status
    assert "ĐANG TẠM DỪNG (bởi @admin" in status
    assert "bảo trì định kỳ" in status
    assert "Hàng đợi: 0/1 unit xong" in status
    assert "Paused unit do lỗi: 1" in status
    assert "Thông báo:" in status

    scan_reply = execute_command(conn, "scan", "", user_id=ADMIN_ID, username="admin", now_ts=FIXED_NOW_TS)
    assert f"Đã yêu cầu quét {len(C.SOURCE_CHANNELS)} kênh nguồn" in scan_reply
    assert scan_is_pending(conn) is True

    resume = execute_command(conn, "resume", "", user_id=ADMIN_ID, username="admin2", now_ts=FIXED_NOW_TS + 10)
    assert "Đã bỏ tạm dừng điều hành" in resume
    assert "còn 1 unit paused do lỗi" in resume
    assert is_operator_paused(conn) is False
    assert operator_pause_info(conn)["resumed_by"] == "@admin2"

    again = execute_command(conn, "resume", "", user_id=ADMIN_ID, username="admin2", now_ts=FIXED_NOW_TS + 20)
    assert "không ở trạng thái tạm dừng điều hành" in again
    assert "Còn 1 unit paused do lỗi" in again

    status2 = execute_command(conn, "status", "", user_id=ADMIN_ID, username="admin", now_ts=FIXED_NOW_TS + 20)
    assert "Điều hành: đang chạy bình thường" in status2
    assert "chờ=0" in status2

    assert execute_command(conn, "unknown", "", user_id=ADMIN_ID) == control.HELP_TEXT
    assert execute_command(conn, "help", "", user_id=ADMIN_ID) == control.HELP_TEXT
    assert "/pause" in control.HELP_TEXT and "/scan" in control.HELP_TEXT
    conn.close()


# ----------------------------------------------------------------------
# poll_once / authorization / update offset
# ----------------------------------------------------------------------
def test_poll_once_explicit_admin_executes_and_persists_offset(tmp_path):
    conn = open_db(tmp_path)
    fakes = ControlFakes(updates=[make_update(500, "/pause bảo trì", message_id=77)])
    counts = poll_once(
        conn, make_cfg(), now_fn=Clock(),
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
        get_me_fn=fakes.me,
    )
    assert counts == {"updates": 1, "handled": 1, "replies": 1, "ignored": 0, "denied": 0}
    assert fakes.member_calls == []  # explicit admin id skips getChatMember
    assert fakes.me_calls == 0  # no @target in the command means no getMe needed
    assert fakes.update_calls == [(TOKEN, 0, 25)]
    assert len(fakes.replies) == 1
    token, chat_id, text, reply_to = fakes.replies[0]
    assert (token, chat_id, reply_to) == (TOKEN, CHAT, 77)
    assert "Đã bật tạm dừng điều hành" in text
    assert is_operator_paused(conn) is True
    assert dbm.meta_get(conn, "control.update_offset") == "501"

    # Next poll asks for offset 501 from Telegram.
    fakes.updates = []
    counts2 = poll_once(
        conn, make_cfg(), now_fn=Clock(),
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
        get_me_fn=fakes.me,
    )
    assert counts2["updates"] == 0
    assert fakes.update_calls[-1] == (TOKEN, 501, 25)
    assert dbm.meta_get(conn, "control.update_offset") == "501"
    conn.close()


def test_poll_once_non_admin_denied_member_cache_and_fail_closed(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    cache: dict[int, tuple[str, float]] = {}
    fakes = ControlFakes(
        updates=[make_update(10, "/pause hacked", user_id=2002, username="guest", message_id=11)],
        members={2002: {"status": "member"}},
    )
    counts = poll_once(
        conn, make_cfg(), now_fn=clock, member_cache=cache,
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
    )
    assert counts["denied"] == 1 and counts["handled"] == 0
    assert is_operator_paused(conn) is False
    assert fakes.member_calls == [(CHAT, 2002)]
    assert "Chỉ quản trị viên" in fakes.replies[-1][2]
    assert dbm.meta_get(conn, "control.update_offset") == "11"

    # Cached denial within 60s does not call getChatMember again.
    clock.advance(30)
    fakes.updates = [make_update(11, "/status", user_id=2002, username="guest", message_id=12)]
    counts = poll_once(
        conn, make_cfg(), now_fn=clock, member_cache=cache,
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
    )
    assert counts["denied"] == 1
    assert len(fakes.member_calls) == 1

    # After cache expiry, a Telegram failure fails closed (denied).
    clock.advance(31)
    fakes.members[2002] = NotifyError("getChatMember failed")
    fakes.updates = [make_update(12, "/pause again", user_id=2002, username="guest", message_id=13)]
    counts = poll_once(
        conn, make_cfg(), now_fn=clock, member_cache=cache,
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
    )
    assert counts["denied"] == 1
    assert is_operator_paused(conn) is False

    # A non-admin who is a verified group administrator is authorized.
    fakes.members[3003] = {"status": "administrator"}
    fakes.updates = [make_update(13, "/scan", user_id=3003, username="groupadmin", message_id=14)]
    counts = poll_once(
        conn, make_cfg(), now_fn=clock, member_cache=cache,
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
    )
    assert counts["handled"] == 1
    assert scan_is_pending(conn) is True
    assert "Đã yêu cầu quét" in fakes.replies[-1][2]
    conn.close()


def test_poll_once_creator_and_anonymous_admin_authorized(tmp_path):
    conn = open_db(tmp_path)
    fakes = ControlFakes(
        updates=[
            make_update(1, "/pause creator", user_id=4004, username="owner", message_id=1),
            make_update(
                2, "/resume", user_id=ANONYMOUS_ADMIN_ID, username="Group", is_bot=True,
                message_id=2, sender_chat={"id": CHAT, "type": "supergroup"},
            ),
        ],
        members={4004: {"status": "creator"}},
    )
    counts = poll_once(
        conn, make_cfg(), now_fn=Clock(),
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
        get_me_fn=fakes.me,
    )
    assert counts["handled"] == 2 and counts["denied"] == 0
    assert is_operator_paused(conn) is False
    assert operator_pause_info(conn)["by"] == "@owner"
    assert operator_pause_info(conn)["resumed_by"] == "@Group"
    assert len(fakes.member_calls) == 1  # anonymous admin never calls getChatMember
    assert dbm.meta_get(conn, "control.update_offset") == "3"
    conn.close()


def test_poll_once_ignores_wrong_chat_bots_other_commands_and_targets(tmp_path):
    conn = open_db(tmp_path)
    fakes = ControlFakes(updates=[
        make_update(1, "/pause", chat_id=-100999, message_id=1),
        make_update(2, "/pause", user_id=555, username="otherbot", is_bot=True, message_id=2),
        make_update(3, "/pause", user_id=9999, username="someone", message_id=3),
        make_update(4, "just chatting", message_id=4),
        make_update(5, None, message_id=5),
        make_update(6, "/status@OtherBot", message_id=6),
        make_update(7, "/start", message_id=7),
        make_update(8, "", include_message=False),
        make_update(9, "/status@edzcontrolbot", message_id=9),
    ])
    counts = poll_once(
        conn, make_cfg(), now_fn=Clock(),
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
        get_me_fn=fakes.me,
    )
    # update 3 (non-admin), 7 (/start -> help) and 9 (/status@edzcontrolbot) reply.
    assert counts["handled"] == 2
    assert counts["replies"] == 3
    assert counts["denied"] == 1
    assert counts["ignored"] == 6
    assert fakes.member_calls == [(CHAT, 9999)]
    assert fakes.me_calls == 1
    assert "Chỉ quản trị viên" in fakes.replies[0][2]
    assert fakes.replies[1][2] == control.HELP_TEXT
    assert "edz-lite 0.1.0" in fakes.replies[2][2]
    assert dbm.meta_get(conn, "control.update_offset") == "10"
    assert is_operator_paused(conn) is False
    conn.close()


def test_poll_once_unauthorized_targeted_command_still_denied(tmp_path):
    conn = open_db(tmp_path)
    fakes = ControlFakes(
        updates=[make_update(1, "/pause@OtherBot", user_id=2002, username="guest", message_id=1)],
        members={2002: {"status": "member"}},
    )
    counts = poll_once(
        conn, make_cfg(), now_fn=Clock(),
        get_updates_fn=fakes.get_updates, send_fn=fakes.send, get_member_fn=fakes.member,
        get_me_fn=fakes.me, bot_username="edzcontrolbot",
    )
    assert counts["ignored"] == 1
    assert counts["handled"] == 0
    assert fakes.member_calls == []
    conn.close()


def test_run_control_loop_handles_conflict_and_redacts_token(tmp_path, monkeypatch, capsys):
    conn = open_db(tmp_path)
    cfg = make_cfg()
    calls = {"n": 0}
    sleeps: list[float] = []

    def fake_poll(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise NotifyError(f"409 Conflict: terminated by other getUpdates request {TOKEN}")
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return {"updates": 0, "handled": 0, "replies": 0, "ignored": 0, "denied": 0}

    monkeypatch.setattr(control, "poll_once", fake_poll)
    run_control_loop(conn, cfg, sleep_fn=sleeps.append)
    out = capsys.readouterr().out
    assert TOKEN not in out
    assert "409" in out
    assert sleeps == [10.0]


def test_poll_once_does_not_raise_when_reply_send_fails(tmp_path):
    conn = open_db(tmp_path)

    def broken_send(*_args, **_kwargs):
        raise NotifyError("send failed")

    fakes = ControlFakes(updates=[make_update(1, "/pause", message_id=1)])
    counts = poll_once(
        conn, make_cfg(), now_fn=Clock(),
        get_updates_fn=fakes.get_updates, send_fn=broken_send, get_member_fn=fakes.member,
        get_me_fn=fakes.me,
    )
    # Command executed, reply failure swallowed, offset still advanced.
    assert is_operator_paused(conn) is True
    assert counts["handled"] == 1 and counts["replies"] == 0
    assert dbm.meta_get(conn, "control.update_offset") == "2"
    conn.close()


def test_redact_secrets_already_used_by_control():
    assert TOKEN not in redact_secrets(f"error {TOKEN}", [TOKEN])
