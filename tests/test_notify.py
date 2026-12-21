from __future__ import annotations

import io
import time
import urllib.error
from types import SimpleNamespace

import pytest

from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite import notify as notify_mod
from edz_lite.notify import (
    MAX_MESSAGE_CHARS,
    Notifier,
    NotifyConfig,
    NotifyError,
    bot_api_call,
    redact_secrets,
    send_bot_message,
    truncate,
)
from edz_lite_helpers import (
    FIXED_NOW_TS,
    insert_downloads,
    insert_uploads,
    make_download,
    make_upload,
    open_db,
)

TOKEN = "123456789:AAFakeTokenValueForTests_0123456789"
CHAT = C.CONTROL_CHAT_ID


class Clock:
    def __init__(self, now: float = FIXED_NOW_TS) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


class FakeSender:
    def __init__(self, errors=None) -> None:
        self.sent: list[tuple[str, object, str]] = []
        self.errors = list(errors or [])

    def __call__(self, token, chat_id, text):
        if self.errors:
            err = self.errors.pop(0)
            if err is not None:
                raise err
        self.sent.append((token, chat_id, text))
        return {"ok": True, "message_id": 1000 + len(self.sent)}


def make_config(**overrides) -> NotifyConfig:
    values = dict(
        chat_id=CHAT,
        token=TOKEN,
        enabled=True,
        summary_hours=12.0,
        retry_threshold=3,
        disk_min_gb=20.0,
        max_per_run=10,
        min_interval=0.0,
        backlog=False,
        max_attempts=3,
        disk_path="/data",
        token_source="EDZ_LITE_NOTIFY_TOKEN",
    )
    values.update(overrides)
    return NotifyConfig(**values)


def make_notifier(conn, *, clock=None, sender=None, config=None, free_gb=100.0, **kwargs) -> Notifier:
    clock = clock or Clock()
    sender = sender or FakeSender()

    def disk_usage(path):
        return SimpleNamespace(total=100e9, used=(100.0 - free_gb) * 1e9, free=free_gb * 1e9)

    return Notifier(
        conn,
        config or make_config(),
        now_fn=clock,
        send_fn=sender,
        disk_usage_fn=disk_usage,
        **kwargs,
    )


# ----------------------------------------------------------------------
# Config / redaction / truncation
# ----------------------------------------------------------------------
def test_config_from_env_fallbacks_and_safe_summary():
    empty = NotifyConfig.from_env({})
    assert empty.configured is False
    assert empty.chat_id == C.CONTROL_CHAT_ID
    assert empty.token is None
    assert empty.safe_summary()["configured"] is False

    cfg = NotifyConfig.from_env({"TG_SENDER_4_TOKEN": TOKEN})
    assert cfg.configured is True
    assert cfg.token == TOKEN
    assert cfg.token_source == "TG_SENDER_4_TOKEN"

    priority = NotifyConfig.from_env({
        "EDZ_LITE_NOTIFY_TOKEN": "999:notify-token-value-1234567890",
        "TG_SENDER_4_TOKEN": TOKEN,
        "TG_SENDER_1_TOKEN": "111:other-token-value-1234567890",
    })
    assert priority.token == "999:notify-token-value-1234567890"
    assert priority.token_source == "EDZ_LITE_NOTIFY_TOKEN"

    priority2 = NotifyConfig.from_env({
        "TG_SENDER_4_TOKEN": TOKEN,
        "TG_SENDER_1_TOKEN": "111:other-token-value-1234567890",
    })
    assert priority2.token == TOKEN
    assert priority2.token_source == "TG_SENDER_4_TOKEN"

    custom = NotifyConfig.from_env({
        "EDZ_LITE_NOTIFY_TOKEN": TOKEN,
        "EDZ_LITE_NOTIFY_CHAT_ID": "-100999",
        "EDZ_LITE_NOTIFY_SUMMARY_HOURS": "6",
        "EDZ_LITE_NOTIFY_RETRY_THRESHOLD": "4",
        "EDZ_LITE_NOTIFY_DISK_MIN_GB": "35.5",
        "EDZ_LITE_NOTIFY_MAX_PER_RUN": "3",
        "EDZ_LITE_NOTIFY_MIN_INTERVAL": "60",
        "EDZ_LITE_NOTIFY_BACKLOG": "1",
        "EDZ_LITE_NOTIFY_MAX_ATTEMPTS": "7",
        "EDZ_LITE_DATA": "/data",
    })
    assert custom.chat_id == -100999
    assert custom.summary_hours == 6.0
    assert custom.retry_threshold == 4
    assert custom.disk_min_gb == 35.5
    assert custom.max_per_run == 3
    assert custom.min_interval == 60.0
    assert custom.backlog is True
    assert custom.max_attempts == 7
    assert custom.disk_path == "/data"
    summary = custom.safe_summary()
    assert TOKEN not in str(summary)
    assert "-100999" not in str(summary)
    assert summary["token_configured"] is True
    assert summary["configured"] is True

    disabled = NotifyConfig.from_env({"EDZ_LITE_NOTIFY_TOKEN": TOKEN, "EDZ_LITE_NOTIFY_ENABLED": "false"})
    assert disabled.enabled is False
    assert disabled.configured is False

    bad_chat = NotifyConfig.from_env({"EDZ_LITE_NOTIFY_TOKEN": TOKEN, "EDZ_LITE_NOTIFY_CHAT_ID": "abc"})
    assert bad_chat.chat_id is None
    assert bad_chat.configured is False


def test_redact_secrets_and_truncate():
    text = f"POST https://api.telegram.org/bot{TOKEN}/sendMessage token={TOKEN}"
    cleaned = redact_secrets(text)
    assert TOKEN not in cleaned
    assert "<TOKEN>" in cleaned or "<BOT_TOKEN>" in cleaned
    assert "AAFakeTokenValueForTests" not in cleaned
    assert redact_secrets("secret=Sup3rSecretValue", ["Sup3rSecretValue"]) == "secret=<SECRET>"
    assert redact_secrets(None) == ""
    assert truncate("abcdef", 10) == "abcdef"
    assert truncate("abcdefghij", 6) == "abcde…"
    assert len(truncate("x" * 5000, MAX_MESSAGE_CHARS)) == MAX_MESSAGE_CHARS


def test_bot_api_send_message_truncates_redacts_and_omits_parse_mode(monkeypatch):
    captured = {}

    class FakeResponse:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        def read(self, _limit=-1):
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["data"] = request.data.decode("utf-8") if request.data else ""
        captured["timeout"] = timeout
        return FakeResponse(b'{"ok": true, "result": {"message_id": 4242}}')

    monkeypatch.setattr(notify_mod.urllib.request, "urlopen", fake_urlopen)
    result = send_bot_message(TOKEN, CHAT, "hello " + "x" * 5000 + " " + TOKEN)
    assert result == {"ok": True, "message_id": 4242}
    assert captured["url"].startswith(f"https://api.telegram.org/bot{TOKEN}/sendMessage")
    assert captured["method"] == "POST"
    assert "parse_mode" not in captured["data"]
    assert "disable_web_page_preview=true" in captured["data"]
    assert TOKEN not in captured["data"].split("&text=", 1)[1]
    assert "chat_id=-1004306762566" in captured["data"]
    # The sent text is URL-encoded; its decoded length stays within the cap.
    from urllib.parse import parse_qs

    sent_text = parse_qs(captured["data"])["text"][0]
    assert len(sent_text) <= MAX_MESSAGE_CHARS


def test_bot_api_http_and_network_errors_are_token_safe(monkeypatch):
    def http_error(code: int, body: bytes):
        def fake_urlopen(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, code, "err", {}, io.BytesIO(body))

        return fake_urlopen

    monkeypatch.setattr(
        notify_mod.urllib.request,
        "urlopen",
        http_error(401, b'{"ok": false, "description": "Unauthorized"}'),
    )
    with pytest.raises(NotifyError) as excinfo:
        bot_api_call(TOKEN, "sendMessage", {"chat_id": "-1", "text": "x"})
    exc = excinfo.value
    assert exc.permanent is True
    assert exc.http_status == 401
    assert TOKEN not in str(exc)
    assert "401" in str(exc)

    monkeypatch.setattr(
        notify_mod.urllib.request,
        "urlopen",
        http_error(429, b'{"ok": false, "description": "Too Many Requests", "parameters": {"retry_after": 17}}'),
    )
    with pytest.raises(NotifyError) as excinfo:
        bot_api_call(TOKEN, "sendMessage", {"chat_id": "-1", "text": "x"})
    assert excinfo.value.permanent is False
    assert excinfo.value.retry_after == 17.0

    monkeypatch.setattr(
        notify_mod.urllib.request,
        "urlopen",
        http_error(400, b'{"ok": false, "description": "Bad Request: chat not found"}'),
    )
    with pytest.raises(NotifyError) as excinfo:
        bot_api_call(TOKEN, "sendMessage", {"chat_id": "-1", "text": "x"})
    assert excinfo.value.permanent is True

    def network_fail(request, timeout=None):
        raise urllib.error.URLError(f"failed for https://api.telegram.org/bot{TOKEN}/sendMessage")

    monkeypatch.setattr(notify_mod.urllib.request, "urlopen", network_fail)
    with pytest.raises(NotifyError) as excinfo:
        bot_api_call(TOKEN, "sendMessage", {"chat_id": "-1", "text": "x"})
    assert TOKEN not in str(excinfo.value)
    assert "AAFakeToken" not in str(excinfo.value)

    with pytest.raises(NotifyError) as excinfo:
        bot_api_call("", "sendMessage", {})
    assert excinfo.value.permanent is True


# ----------------------------------------------------------------------
# Outbox enqueue / dispatch
# ----------------------------------------------------------------------
def test_enqueue_is_idempotent_and_never_touches_public_tables(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [make_download(1, C.KIND_EDZ, "a.edz", size_bytes=10)])
    insert_uploads(conn, [make_upload(1, "Old.edz", message_id=5)])
    clock = Clock()
    notifier = make_notifier(conn, clock=clock)

    assert notifier.enqueue("k1", "pause", "critical", f"Subj {TOKEN}", "Body " + TOKEN) is True
    assert notifier.enqueue("k1", "pause", "critical", "other", "other") is False
    rows = conn.execute("SELECT * FROM notifications").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["event_key"] == "k1"
    assert row["state"] == "pending"
    assert row["attempts"] == 0
    assert row["created_at"] == dbm.utc_now_str(FIXED_NOW_TS)
    assert TOKEN not in row["subject"]
    assert TOKEN not in row["body"]
    assert conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0

    long_body = "y" * 5000
    assert notifier.enqueue("k2", "summary", "info", "Long", long_body) is True
    body = conn.execute("SELECT body FROM notifications WHERE event_key='k2'").fetchone()[0]
    assert len(body) <= 3600
    conn.close()


def test_dispatch_sends_priority_order_and_marks_sent(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    sender = FakeSender()
    notifier = make_notifier(conn, clock=clock, sender=sender)
    notifier.enqueue("i1", "startup", "info", "Khởi động", "dòng 1")
    notifier.enqueue("w1", "errors", "warning", "Lỗi mới", "chi tiết")
    notifier.enqueue("c1", "pause", "critical", "Cần kiểm tra", "hành động")

    counts = notifier.dispatch()
    assert counts == {"sent": 3, "failed": 0, "retried": 0, "skipped": 0}
    assert [text.splitlines()[0] for _t, _c, text in sender.sent] == [
        "[PAUSE] Cần kiểm tra",
        "[ERROR] Lỗi mới",
        "[STARTUP] Khởi động",
    ]
    assert sender.sent[2][2] == "[STARTUP] Khởi động\ndòng 1"
    assert sender.sent[0][0] == TOKEN and sender.sent[0][1] == CHAT
    rows = {r["event_key"]: r for r in conn.execute("SELECT * FROM notifications")}
    assert {r["state"] for r in rows.values()} == {"sent"}
    # Critical was sent first (1001), warning second (1002), startup last (1003).
    assert rows["c1"]["sent_message_id"] == 1001
    assert rows["w1"]["sent_message_id"] == 1002
    assert rows["i1"]["sent_message_id"] == 1003
    assert all(r["sent_at"] == dbm.utc_now_str(FIXED_NOW_TS) for r in rows.values())
    assert all(r["attempts"] == 1 for r in rows.values())
    # Nothing left to send.
    assert notifier.dispatch() == {"sent": 0, "failed": 0, "retried": 0, "skipped": 0}
    conn.close()


def test_dispatch_info_pacing_uses_min_interval(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    sender = FakeSender()
    notifier = make_notifier(conn, clock=clock, sender=sender, config=make_config(min_interval=300.0))
    notifier.enqueue("info-1", "startup", "info", "Một", "")
    notifier.enqueue("info-2", "summary", "info", "Hai", "")

    first = notifier.dispatch()
    assert first["sent"] == 1
    assert first["skipped"] == 1
    assert len(sender.sent) == 1
    second_row = conn.execute("SELECT * FROM notifications WHERE event_key='info-2'").fetchone()
    assert second_row["state"] == "pending"
    assert second_row["attempts"] == 0
    assert second_row["next_attempt_at"] == pytest.approx(FIXED_NOW_TS + 300.0)
    assert float(dbm.meta_get(conn, "notify.last_info_at")) == pytest.approx(FIXED_NOW_TS)

    clock.advance(120)
    middle = notifier.dispatch()
    assert middle["sent"] == 0
    assert len(sender.sent) == 1

    clock.advance(180)
    last = notifier.dispatch()
    assert last["sent"] == 1
    assert [text.splitlines()[0] for _t, _c, text in sender.sent] == ["[STARTUP] Một", "[SUMMARY] Hai"]
    conn.close()


def test_dispatch_retries_transient_error_with_backoff_then_succeeds(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    sender = FakeSender(errors=[NotifyError("FloodWait", retry_after=15.0)])
    notifier = make_notifier(conn, clock=clock, sender=sender, config=make_config(max_attempts=3))
    notifier.enqueue("k", "errors", "warning", "Lỗi", "body")

    first = notifier.dispatch()
    assert first == {"sent": 0, "failed": 0, "retried": 1, "skipped": 0}
    row = conn.execute("SELECT * FROM notifications WHERE event_key='k'").fetchone()
    assert row["state"] == "pending"
    assert row["attempts"] == 1
    assert row["next_attempt_at"] == pytest.approx(FIXED_NOW_TS + 60.0)
    assert "FloodWait" in row["last_error"]

    clock.advance(59)
    assert notifier.dispatch()["sent"] == 0
    clock.advance(1)
    second = notifier.dispatch()
    assert second == {"sent": 1, "failed": 0, "retried": 0, "skipped": 0}
    row = conn.execute("SELECT * FROM notifications WHERE event_key='k'").fetchone()
    assert row["state"] == "sent"
    assert row["attempts"] == 2
    assert row["sent_message_id"] == 1001
    assert len(sender.sent) == 1
    conn.close()


def test_dispatch_fails_after_max_attempts_without_raising(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    sender = FakeSender(errors=[RuntimeError("temporary bug")] * 2 + [NotifyError("down")])
    notifier = make_notifier(conn, clock=clock, sender=sender, config=make_config(max_attempts=2))
    notifier.enqueue("k", "errors", "warning", "Lỗi", "body")

    first = notifier.dispatch()
    assert first["retried"] == 1
    row = conn.execute("SELECT * FROM notifications WHERE event_key='k'").fetchone()
    assert row["state"] == "pending"
    assert row["attempts"] == 1
    assert "temporary bug" in row["last_error"]

    clock.advance(3600)
    second = notifier.dispatch()
    assert second["failed"] == 1
    row = conn.execute("SELECT * FROM notifications WHERE event_key='k'").fetchone()
    assert row["state"] == "failed"
    assert row["attempts"] == 2
    assert row["next_attempt_at"] is None
    assert row["last_error"]
    # Failed rows are never retried automatically.
    clock.advance(3600)
    assert notifier.dispatch()["sent"] == 0
    conn.close()


def test_dispatch_permanent_error_fails_immediately_and_respects_batch_limit(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    sender = FakeSender(errors=[NotifyError("Bot API 403: Forbidden", http_status=403, permanent=True)])
    notifier = make_notifier(conn, clock=clock, sender=sender, config=make_config(max_per_run=1))
    notifier.enqueue("k1", "errors", "warning", "Một", "")
    notifier.enqueue("k2", "errors", "warning", "Hai", "")

    first = notifier.dispatch()
    assert first == {"sent": 0, "failed": 1, "retried": 0, "skipped": 0}
    row = conn.execute("SELECT * FROM notifications WHERE event_key='k1'").fetchone()
    assert row["state"] == "failed"
    assert row["attempts"] == 1
    # Batch limit of 1 left the second row pending for the next pass.
    assert conn.execute("SELECT state FROM notifications WHERE event_key='k2'").fetchone()[0] == "pending"
    second = notifier.dispatch()
    assert second["sent"] == 1
    assert len(sender.sent) == 1
    conn.close()


def test_dispatch_noop_when_not_configured(tmp_path):
    conn = open_db(tmp_path)
    sender = FakeSender()
    notifier = make_notifier(conn, sender=sender, config=make_config(token=None))
    notifier.enqueue("k", "errors", "warning", "Lỗi", "")
    assert notifier.dispatch() == {"sent": 0, "failed": 0, "retried": 0, "skipped": 0}
    assert sender.sent == []
    assert notifier.poll_new_errors() == 0
    assert notifier.poll_unit_events() == 0
    assert notifier.check_disk() is None
    assert notifier.maybe_startup("boot-1") is None
    assert notifier.maybe_summary(force=True) is None
    assert notifier.tick()["configured"] is False
    conn.close()


def test_reset_stale_sending(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock(FIXED_NOW_TS + 5000)
    notifier = make_notifier(conn, clock=clock)
    with dbm.transaction(conn):
        conn.executemany(
            "INSERT INTO notifications(event_key, category, severity, subject, body, state, "
            "attempts, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            [
                ("old", "errors", "warning", "old", "", "sending", 1,
                 dbm.utc_now_str(FIXED_NOW_TS - 4000), dbm.utc_now_str(FIXED_NOW_TS - 3000)),
                ("new", "errors", "warning", "new", "", "sending", 1,
                 dbm.utc_now_str(FIXED_NOW_TS), dbm.utc_now_str(FIXED_NOW_TS + 4990)),
            ],
        )
    assert notifier.reset_stale_sending(stale_seconds=900.0) == 1
    states = {r["event_key"]: (r["state"], r["last_error"]) for r in conn.execute("SELECT * FROM notifications")}
    assert states["old"] == ("pending", "stale sending reset")
    assert states["new"] == ("sending", None)
    conn.close()


# ----------------------------------------------------------------------
# Event producers
# ----------------------------------------------------------------------
def _insert_error(conn, stt: int, **kwargs):
    values = dict(
        error_group=C.ERR_GROUP_CORRUPT,
        file_part=f"file{stt}.edz",
        source_file=f"src{stt}.7z",
        message_id=100 + stt,
        reason=f"reason {stt}",
        status=C.ERR_STATUS_PART_DELETED,
        occurred_utc="2026-12-19 10:00:00",
    )
    values.update(kwargs)
    with dbm.transaction(conn):
        return dbm.insert_error(conn, **values)


def test_poll_new_errors_baseline_cursor_and_digest(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [make_download(1, C.KIND_EDZ, "a.edz", size_bytes=10)])
    insert_uploads(conn, [make_upload(1, "Old.edz", message_id=5)])
    _insert_error(conn, 1)
    _insert_error(conn, 2)
    clock = Clock()
    sender = FakeSender()
    notifier = make_notifier(conn, clock=clock, sender=sender)

    # Baseline: pre-existing errors do not alert unless backlog is enabled.
    assert notifier.poll_new_errors() == 0
    assert dbm.meta_get(conn, "notify.error_cursor") == "2"
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 0

    _insert_error(conn, 3, reason="bad " + "z" * 400)
    _insert_error(conn, 4, file_part="part4.edz", message_id=None)
    assert notifier.poll_new_errors() == 2
    assert dbm.meta_get(conn, "notify.error_cursor") == "4"
    rows = conn.execute("SELECT * FROM notifications").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["event_key"] == "errors:3-4"
    assert row["category"] == "errors"
    assert row["severity"] == "warning"
    assert row["subject"] == "2 lỗi mới (#3–#4)"
    assert "#3" in row["body"] and "#4" in row["body"]
    assert "part4.edz" in row["body"] and "Msg: —" in row["body"]
    assert "z" * 400 not in row["body"]
    assert len(row["body"]) <= 3600
    # Cursor advanced: no duplicate digest.
    assert notifier.poll_new_errors() == 0
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 1
    # Public tables untouched.
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0] == 1
    conn.close()


def test_poll_new_errors_backlog_batches_ten(tmp_path):
    conn = open_db(tmp_path)
    for stt in range(1, 13):
        _insert_error(conn, stt)
    notifier = make_notifier(conn, config=make_config(backlog=True))
    assert notifier.poll_new_errors() == 10
    keys = [r["event_key"] for r in conn.execute("SELECT event_key FROM notifications ORDER BY id")]
    assert keys == ["errors:1-10"]
    assert notifier.poll_new_errors() == 2
    keys = [r["event_key"] for r in conn.execute("SELECT event_key FROM notifications ORDER BY id")]
    assert keys == ["errors:1-10", "errors:11-12"]
    assert dbm.meta_get(conn, "notify.error_cursor") == "12"
    conn.close()


def _insert_unit(conn, unit_key: str, source_name: str, *, status: str = C.UNIT_PAUSED, order: int = 1):
    with dbm.transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO units(unit_key, unit_order, kind, source_name, status, "
            "updated_at) VALUES(?,?,?,?,?,?)",
            (unit_key, order, C.KIND_EDZ, source_name, status, dbm.utc_now_str(FIXED_NOW_TS)),
        )


def _insert_part(conn, unit_key: str, name: str, status: str):
    with dbm.transaction(conn):
        cur = conn.execute(
            "INSERT INTO output_parts(unit_key, origin_key, origin_member, part_name, part_name_norm, "
            "source_file, local_path, size_bytes, sha256, status, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (unit_key, "o000", "", name, name.lower(), "src.edz", "/tmp/" + name, 1, "", status,
             dbm.utc_now_str(FIXED_NOW_TS)),
        )
        return int(cur.lastrowid)


def test_poll_unit_events_pause_retry_threshold_and_cursor(tmp_path):
    conn = open_db(tmp_path)
    _insert_unit(conn, "row:1", "Pack.7z")
    part_id = _insert_part(conn, "row:1", "P.001.edz", C.PART_POSTING)
    # Pre-existing event is the baseline (skipped).
    with dbm.transaction(conn):
        dbm.log_event(conn, "unit.manual_review", unit_key="row:1", detail={"error": "old"}, now_ts=FIXED_NOW_TS)
    clock = Clock()
    notifier = make_notifier(conn, clock=clock)

    assert notifier.poll_unit_events() == 0
    assert int(dbm.meta_get(conn, "notify.event_cursor")) == 1

    with dbm.transaction(conn):
        dbm.log_event(
            conn, "unit.retry_wait", unit_key="row:1",
            detail={"attempts": 2, "error": "FloodWait", "next_attempt_at": FIXED_NOW_TS + 100},
            now_ts=FIXED_NOW_TS,
        )
        dbm.log_event(
            conn, "unit.retry_wait", unit_key="row:1",
            detail={"attempts": 3, "error": "FloodWait again", "next_attempt_at": FIXED_NOW_TS + 200},
            now_ts=FIXED_NOW_TS,
        )
        dbm.log_event(
            conn, "unit.manual_review", unit_key="row:1",
            detail={"error": "ambiguous send", "attempts": 2}, now_ts=FIXED_NOW_TS,
        )
        dbm.log_event(conn, "unit.unexpected_error", unit_key="row:1", detail={"error": "boom"}, now_ts=FIXED_NOW_TS)
        dbm.log_event(conn, "unit.start", unit_key="row:1", detail={}, now_ts=FIXED_NOW_TS)
        dbm.log_event(conn, "unit.paused_exhausted", unit_key="row:1", detail={"attempts": 5, "error": "max"}, now_ts=FIXED_NOW_TS)
    events = conn.execute("SELECT id, event FROM events ORDER BY id").fetchall()
    # event ids: 1 baseline, 2 retry(2), 3 retry(3), 4 manual_review, 5 unexpected, 6 start, 7 exhausted
    retry_high = next(e["id"] for e in events if e["id"] == 3)
    manual = next(e["id"] for e in events if e["id"] == 4)
    unexpected = next(e["id"] for e in events if e["id"] == 5)
    exhausted = next(e["id"] for e in events if e["id"] == 7)

    assert notifier.poll_unit_events() == 4
    rows = conn.execute("SELECT * FROM notifications ORDER BY id").fetchall()
    by_key = {r["event_key"]: r for r in rows}
    assert set(by_key) == {
        f"retry:row:1:{retry_high}",
        f"pause:row:1:{manual}",
        f"pause:row:1:{unexpected}",
        f"pause:row:1:{exhausted}",
    }
    assert "row:1" in by_key[f"pause:row:1:{manual}"]["subject"]
    assert "Pack.7z" in by_key[f"pause:row:1:{manual}"]["subject"]
    manual_body = by_key[f"pause:row:1:{manual}"]["body"]
    assert f"#{part_id} P.001.edz" in manual_body
    assert f"resolve-part --part-id {part_id}" in manual_body
    assert "ambiguous send" in manual_body
    assert "Thử lại lần 3" in by_key[f"retry:row:1:{retry_high}"]["body"]
    assert by_key[f"pause:row:1:{exhausted}"]["severity"] == "critical"
    assert by_key[f"retry:row:1:{retry_high}"]["category"] == "retry"
    assert by_key[f"retry:row:1:{retry_high}"]["unit_key"] == "row:1"
    cursor = int(dbm.meta_get(conn, "notify.event_cursor"))
    assert cursor == max(e["id"] for e in events)
    # Second pass never re-enqueues.
    assert notifier.poll_unit_events() == 0
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 4
    conn.close()


def test_retry_alert_is_throttled_per_unit_per_cooldown(tmp_path):
    conn = open_db(tmp_path)
    _insert_unit(conn, "row:1", "Pack.7z")
    clock = Clock()
    notifier = make_notifier(conn, clock=clock)
    assert notifier.poll_unit_events() == 0  # baseline cursor

    for i in range(3):
        with dbm.transaction(conn):
            dbm.log_event(
                conn, "unit.retry_wait", unit_key="row:1",
                detail={"attempts": 4 + i, "error": "FloodWait", "next_attempt_at": FIXED_NOW_TS + 60},
                now_ts=FIXED_NOW_TS,
            )
    assert notifier.poll_unit_events() == 1

    clock.advance(600)
    with dbm.transaction(conn):
        dbm.log_event(
            conn, "unit.retry_wait", unit_key="row:1",
            detail={"attempts": 9, "error": "FloodWait", "next_attempt_at": FIXED_NOW_TS + 700},
            now_ts=FIXED_NOW_TS + 600,
        )
    assert notifier.poll_unit_events() == 0  # still inside the one-hour cooldown

    clock.advance(3600)
    with dbm.transaction(conn):
        dbm.log_event(
            conn, "unit.retry_wait", unit_key="row:1",
            detail={"attempts": 10, "error": "FloodWait", "next_attempt_at": FIXED_NOW_TS + 4300},
            now_ts=FIXED_NOW_TS + 4200,
        )
    assert notifier.poll_unit_events() == 1

    _insert_unit(conn, "row:2", "Pack2.7z")
    with dbm.transaction(conn):
        dbm.log_event(
            conn, "unit.retry_wait", unit_key="row:2",
            detail={"attempts": 5, "error": "FloodWait", "next_attempt_at": FIXED_NOW_TS + 4300},
            now_ts=FIXED_NOW_TS + 4200,
        )
    assert notifier.poll_unit_events() == 1
    total = conn.execute("SELECT COUNT(*) FROM notifications WHERE category='retry'").fetchone()[0]
    assert total == 3
    conn.close()


def test_check_disk_low_once_per_day_and_recovery(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    state = {"free_gb": 10.0}
    sender = FakeSender()

    def disk_usage(path):
        free = state["free_gb"] * 1e9
        return SimpleNamespace(total=100e9, used=100e9 - free, free=free)

    notifier = Notifier(
        conn, make_config(disk_min_gb=20.0), now_fn=clock, send_fn=sender, disk_usage_fn=disk_usage
    )
    key = notifier.check_disk()
    assert key == "disk:low:20261219"
    assert dbm.meta_get(conn, "notify.disk_state") == "low"
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 1
    assert conn.execute("SELECT severity, category FROM notifications").fetchone()[:] == ("critical", "disk")

    # Still low on the same day: no new notification.
    clock.advance(60)
    assert notifier.check_disk() is None
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 1

    # Still low on the next day: one daily reminder.
    clock.advance(86400)
    assert notifier.check_disk() == "disk:low:20261220"
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 2

    # Recovered: info notification and state reset.
    state["free_gb"] = 50.0
    clock.advance(60)
    recovered = notifier.check_disk()
    assert recovered is not None and recovered.startswith("disk:recovered:")
    assert dbm.meta_get(conn, "notify.disk_state") == "ok"
    row = conn.execute("SELECT * FROM notifications WHERE event_key=?", (recovered,)).fetchone()
    assert row["severity"] == "info"
    # Another healthy check: nothing new.
    clock.advance(60)
    assert notifier.check_disk() is None
    conn.close()


def test_maybe_startup_dedupes_by_boot_id(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    sender = FakeSender()
    notifier = make_notifier(conn, clock=clock, sender=sender, config=make_config(min_interval=0.0))
    key = notifier.maybe_startup("boot-abc")
    assert key == "startup:boot-abc"
    assert notifier.maybe_startup("boot-abc") is None
    row = conn.execute("SELECT * FROM notifications WHERE event_key='startup:boot-abc'").fetchone()
    assert row["category"] == "startup"
    assert row["severity"] == "info"
    assert "Hàng đợi" in row["body"]
    assert "Đã đăng" in row["body"]
    assert "edz-lite 0.1.0" in row["subject"]
    assert TOKEN not in row["subject"] + row["body"]
    # New boot id creates a new notification.
    assert notifier.maybe_startup("boot-def") == "startup:boot-def"
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 2
    conn.close()


def test_maybe_summary_baseline_period_bucket_and_force(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    sender = FakeSender()
    notifier = make_notifier(conn, clock=clock, sender=sender, config=make_config(summary_hours=12.0))

    # First run sets the baseline and does not alert immediately.
    assert notifier.maybe_summary() is None
    assert dbm.meta_get(conn, "notify.last_summary_at") == str(FIXED_NOW_TS)
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 0

    clock.advance(11 * 3600)
    assert notifier.maybe_summary() is None

    clock.advance(3600)
    enqueued_at = clock.now
    key = notifier.maybe_summary()
    assert key is not None and key.startswith("summary:")
    row = conn.execute("SELECT * FROM notifications WHERE event_key=?", (key,)).fetchone()
    assert row["category"] == "summary"
    assert row["severity"] == "info"
    assert "12h" in row["subject"]
    assert "Trong kỳ" in row["body"]
    assert dbm.meta_get(conn, "notify.last_summary_at") == str(enqueued_at)

    # Same bucket: scheduler does not duplicate.
    assert notifier.maybe_summary() is None
    # Force creates a manual variant even inside an existing bucket.
    forced = notifier.maybe_summary(force=True)
    assert forced is not None and forced.startswith(key + ":manual:")
    conn.close()


def test_enqueue_crash_and_tick_error_isolation(tmp_path):
    conn = open_db(tmp_path)
    clock = Clock()
    sender = FakeSender()
    notifier = make_notifier(conn, clock=clock, sender=sender)
    key = notifier.enqueue_crash(RuntimeError(f"boom {TOKEN}"), boot_id="boot-1")
    assert key.startswith("crash:boot-1:")
    row = conn.execute("SELECT * FROM notifications WHERE event_key=?", (key,)).fetchone()
    assert row["category"] == "crash"
    assert row["severity"] == "critical"
    assert TOKEN not in row["body"]

    # tick dispatches safely and reports dispatched counts
    result = notifier.tick()
    assert result["configured"] is True
    assert result["dispatch"]["sent"] == 1
    assert row["event_key"] in [r["event_key"] for r in conn.execute("SELECT * FROM notifications")]

    # A broken producer inside tick is captured as *_error, never raised, token redacted.
    def broken(*_args, **_kwargs):
        raise RuntimeError(f"kaput {TOKEN}")

    notifier.poll_new_errors = broken  # type: ignore[method-assign]
    result = notifier.tick()
    assert "errors_error" in result
    assert TOKEN not in result["errors_error"]
    conn.close()


def test_send_test_and_preflight(tmp_path):
    conn = open_db(tmp_path)
    sender = FakeSender()
    notifier = make_notifier(conn, sender=sender)
    result = notifier.send_test()
    assert result["ok"] is True
    assert len(sender.sent) == 1
    text = sender.sent[0][2]
    assert text.startswith("[TEST]")
    assert TOKEN not in text

    unconfigured = make_notifier(conn, sender=sender, config=make_config(token=None))
    with pytest.raises(NotifyError):
        unconfigured.send_test()
    assert unconfigured.preflight() == {"configured": False, "ok": True}

    calls = []

    def api(token, method, params=None, timeout=15.0):
        calls.append(method)
        if method == "getMe":
            return {"id": 777, "username": "edz_control_bot"}
        if method == "getChat":
            return {"title": "OUMIJIA EDZ Control", "type": "supergroup"}
        if method == "getChatMember":
            assert params["user_id"] == "777"
            return {"status": "member"}
        raise AssertionError(method)

    ok = make_notifier(conn, api_fn=api, config=make_config(token="777:abcdefghijklmnopqrstuvwxyz0123456789"))
    pre = ok.preflight()
    assert pre["ok"] is True
    assert pre["bot_username"] == "edz_control_bot"
    assert pre["chat_title"] == "OUMIJIA EDZ Control"
    assert pre["bot_member_status"] == "member"
    assert "warnings" in pre
    assert calls == ["getMe", "getChat", "getChatMember"]
    assert "777:abcdefghijklmnopqrstuvwxyz0123456789" not in str(pre)

    def api_fail(token, method, params=None, timeout=15.0):
        raise NotifyError(f"Lỗi mạng Bot API ({method}): 401 for token {token}", permanent=True)

    bad = make_notifier(conn, api_fn=api_fail, config=make_config(token="777:abcdefghijklmnopqrstuvwxyz0123456789"))
    pre_bad = bad.preflight()
    assert pre_bad["ok"] is False
    assert "777:abcdefghijklmnopqrstuvwxyz0123456789" not in str(pre_bad)
    conn.close()
