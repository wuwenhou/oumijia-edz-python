from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "edz-lite-watchdog.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("edz_lite_watchdog", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wd = _load_module()

NOW = __import__("datetime").datetime(2026, 12, 19, 10, 0, 0, tzinfo=__import__("datetime").timezone.utc).timestamp()
TOKEN = "123456789:AAFakeTokenValueForTests_0123456789"


def snapshot_running(**overrides):
    snap = {
        "found": True,
        "running": True,
        "status": "running",
        "exit_code": 0,
        "oom_killed": False,
        "started_at": "2026-12-19T09:00:00Z",
        "finished_at": "0001-01-01T00:00:00Z",
        "restart_count": 0,
        "container_id": "abc123def456",
        "name": "edz-lite",
    }
    snap.update(overrides)
    return snap


def snapshot_down(**overrides):
    snap = snapshot_running(
        running=False, status="exited", exit_code=137, oom_killed=True,
        finished_at="2026-12-19T09:59:00Z",
    )
    snap.update(overrides)
    return snap


def test_parse_env_file_and_resolve_settings(tmp_path):
    env_file = tmp_path / "edz-lite.env"
    env_file.write_text(
        "# comment\n"
        f"TG_SENDER_4_TOKEN=\"{TOKEN}\"\n"
        "export EDZ_LITE_NOTIFY_CHAT_ID='-1004306762566'\n"
        "EDZ_LITE_NOTIFY_DISK_MIN_GB=33\n"
        "MALFORMED LINE\n",
        encoding="utf-8",
    )
    parsed = wd.parse_env_file(env_file)
    assert parsed["TG_SENDER_4_TOKEN"] == TOKEN
    assert parsed["EDZ_LITE_NOTIFY_CHAT_ID"] == "-1004306762566"
    assert parsed["EDZ_LITE_NOTIFY_DISK_MIN_GB"] == "33"
    assert wd.parse_env_file(tmp_path / "missing.env") == {}

    settings = wd.resolve_notify_settings(str(env_file), environ={})
    assert settings["token"] == TOKEN
    assert settings["token_source"] == "TG_SENDER_4_TOKEN"
    assert settings["chat_id"] == "-1004306762566"
    assert settings["disk_min_gb"] == 33.0
    assert settings["enabled"] is True

    # Process environment overrides the env file.
    override = wd.resolve_notify_settings(
        str(env_file),
        environ={"EDZ_LITE_NOTIFY_TOKEN": "999:override-token-1234567890", "EDZ_LITE_NOTIFY_ENABLED": "0"},
    )
    assert override["token"] == "999:override-token-1234567890"
    assert override["token_source"] == "EDZ_LITE_NOTIFY_TOKEN"
    assert override["enabled"] is False

    empty = wd.resolve_notify_settings(None, environ={})
    assert empty["token"] == ""
    assert empty["chat_id"] == "-1004306762566"
    assert empty["disk_min_gb"] == 20.0


def test_evaluate_first_run_running_records_without_alert():
    state, events = wd.evaluate(
        {}, snapshot_running(), container="edz-lite", now_ts=NOW,
        free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert events == []
    assert state["container_running"] is True
    assert state["restart_count"] == 0
    assert state["disk_state"] == "ok"
    assert state["container_id"] == "abc123def456"


def test_evaluate_down_alerts_once_per_day_and_recovery():
    state, _ = wd.evaluate(
        {}, snapshot_running(), container="edz-lite", now_ts=NOW - 86400,
        free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    state, events = wd.evaluate(
        state, snapshot_down(), container="edz-lite", now_ts=NOW,
        free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(events) == 1
    ev = events[0]
    assert ev["key"] == "watchdog:down:abc123def456:2026-12-19T09:00:00Z:20261219"
    assert ev["severity"] == "critical"
    assert "KHÔNG chạy" in ev["text"]
    assert "ExitCode: 137 · OOMKilled" in ev["text"]
    assert "RestartCount: 0" in ev["text"]
    assert state["container_running"] is False

    # Still down on the same day: same key, deduped by queue_events.
    state, events_same_day = wd.evaluate(
        state, snapshot_down(), container="edz-lite", now_ts=NOW + 60,
        free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert [e["key"] for e in events_same_day] == [ev["key"]]

    # Still down on the next UTC day: new key -> daily reminder.
    state, events_next_day = wd.evaluate(
        state, snapshot_down(), container="edz-lite", now_ts=NOW + 86400,
        free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(events_next_day) == 1
    assert events_next_day[0]["key"].endswith(":20261220")
    assert events_next_day[0]["key"] != ev["key"]

    # Recovery.
    state, recovered = wd.evaluate(
        state, snapshot_running(started_at="2026-12-20T10:05:00Z"), container="edz-lite",
        now_ts=NOW + 86460, free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(recovered) == 1
    assert recovered[0]["key"].startswith("watchdog:recovered:")
    assert recovered[0]["severity"] == "info"
    assert "đã chạy lại" in recovered[0]["text"]
    assert state["container_running"] is True


def test_evaluate_restart_detection_by_started_restarts_and_container_id():
    state, _ = wd.evaluate(
        {}, snapshot_running(), container="edz-lite", now_ts=NOW,
        free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    # Stable: no event.
    state, events = wd.evaluate(
        state, snapshot_running(), container="edz-lite", now_ts=NOW + 60,
        free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert events == []

    # RestartCount increased.
    state, events = wd.evaluate(
        state, snapshot_running(restart_count=2), container="edz-lite", now_ts=NOW + 120,
        free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(events) == 1
    assert events[0]["key"].startswith("watchdog:restart:")
    assert events[0]["severity"] == "warning"
    assert "RestartCount tăng 0 → 2" in events[0]["text"]

    # StartedAt changed.
    _, events = wd.evaluate(
        state, snapshot_running(restart_count=2, started_at="2026-12-19T10:05:00Z"),
        container="edz-lite", now_ts=NOW + 180, free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(events) == 1
    assert "StartedAt thay đổi" in events[0]["text"]

    # Container recreated (new ID).
    _, events = wd.evaluate(
        state, snapshot_running(restart_count=2, container_id="fff999eee888"),
        container="edz-lite", now_ts=NOW + 240, free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(events) == 1
    assert "container ID thay đổi" in events[0]["text"]

    # Container missing.
    _, events = wd.evaluate(
        state, {"found": False, "running": False, "error": "No such object"},
        container="edz-lite", now_ts=NOW + 300, free_gb=100.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(events) == 1
    assert "No such object" in events[0]["text"]


def test_evaluate_disk_low_daily_reminder_and_recovery():
    state, events = wd.evaluate(
        {}, snapshot_running(), container="edz-lite", now_ts=NOW,
        free_gb=9.5, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(events) == 1
    assert events[0]["key"] == "watchdog:disk:low:20261219"
    assert "còn 9.5 GB" in events[0]["text"]
    assert state["disk_state"] == "low"
    assert state["disk_alert_date"] == "20261219"

    # Same day still low: no event.
    state, events = wd.evaluate(
        state, snapshot_running(), container="edz-lite", now_ts=NOW + 60,
        free_gb=9.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert events == []

    # Next day still low: daily reminder.
    state, events = wd.evaluate(
        state, snapshot_running(), container="edz-lite", now_ts=NOW + 86400,
        free_gb=8.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert [e["key"] for e in events] == ["watchdog:disk:low:20261220"]

    # Recovered.
    state, events = wd.evaluate(
        state, snapshot_running(), container="edz-lite", now_ts=NOW + 86460,
        free_gb=40.0, disk_min_gb=20.0, disk_path="/data",
    )
    assert len(events) == 1
    assert events[0]["key"].startswith("watchdog:disk:ok:")
    assert events[0]["severity"] == "info"
    assert state["disk_state"] == "ok"

    # Unknown disk usage keeps previous state and emits nothing.
    state, events = wd.evaluate(
        state, snapshot_running(), container="edz-lite", now_ts=NOW + 86520,
        free_gb=None, disk_min_gb=20.0, disk_path="/data",
    )
    assert events == []


def test_queue_events_dedupes_pending_and_sent_keys():
    state: dict = {}
    events = [
        {"key": "k1", "severity": "critical", "text": "one"},
        {"key": "k2", "severity": "info", "text": "two"},
    ]
    pending = wd.queue_events(state, events, NOW)
    assert [item["key"] for item in pending] == ["k1", "k2"]
    # Same keys again while pending: no duplicates.
    wd.queue_events(state, events, NOW + 1)
    assert [item["key"] for item in state["pending"]] == ["k1", "k2"]
    # Mark k1 sent; re-evaluating the same transition must not re-queue it.
    state["pending"] = [item for item in state["pending"] if item["key"] == "k2"]
    state["sent_keys"] = ["k1"]
    wd.queue_events(state, [{"key": "k1", "severity": "critical", "text": "one"}], NOW + 2)
    assert [item["key"] for item in state["pending"]] == ["k2"]
    # A brand new key is queued.
    wd.queue_events(state, [{"key": "k3", "severity": "warning", "text": "three"}], NOW + 3)
    assert [item["key"] for item in state["pending"]] == ["k2", "k3"]
    assert len(state["recent_events"]) == 6


def test_dispatch_pending_success_retry_permanent_and_batch_limit():
    state: dict = {}
    wd.queue_events(
        state,
        [
            {"key": "a", "severity": "critical", "text": "first"},
            {"key": "b", "severity": "info", "text": "second"},
        ],
        NOW,
    )
    sent_texts: list[str] = []

    def ok_send(token, chat_id, text):
        sent_texts.append(text)
        return {"ok": True, "message_id": 1}

    counts = wd.dispatch_pending(
        state, token=TOKEN, chat_id="-1", now_ts=NOW, max_per_run=1, send_fn=ok_send
    )
    assert counts == {"sent": 1, "failed": 0, "deferred": 1}
    assert sent_texts == ["first"]
    assert state["sent_keys"] == ["a"]
    assert [item["key"] for item in state["pending"]] == ["b"]

    # Failure: backoff and redacted error, item stays pending.
    def fail_send(token, chat_id, text):
        raise RuntimeError(f"boom for token {TOKEN}")

    counts = wd.dispatch_pending(
        state, token=TOKEN, chat_id="-1", now_ts=NOW + 1, max_per_run=10, send_fn=fail_send
    )
    assert counts == {"sent": 0, "failed": 1, "deferred": 0}
    item = state["pending"][0]
    assert item["attempts"] == 1
    assert item["next_attempt_at"] == pytest.approx(NOW + 1 + 60.0)
    assert TOKEN not in item["last_error"]
    assert "boom" in item["last_error"]

    # Not due yet: deferred, no send attempt.
    calls = {"n": 0}

    def counting_send(token, chat_id, text):
        calls["n"] += 1
        return {"ok": True, "message_id": 2}

    counts = wd.dispatch_pending(
        state, token=TOKEN, chat_id="-1", now_ts=NOW + 30, max_per_run=10, send_fn=counting_send
    )
    assert counts == {"sent": 0, "failed": 0, "deferred": 1}
    assert calls["n"] == 0

    # Due again: succeeds.
    counts = wd.dispatch_pending(
        state, token=TOKEN, chat_id="-1", now_ts=NOW + 62, max_per_run=10, send_fn=counting_send
    )
    assert counts == {"sent": 1, "failed": 0, "deferred": 0}
    assert calls["n"] == 1
    assert state["pending"] == []
    assert state["sent_keys"] == ["a", "b"]

    # Permanent error backs off at least 900s.
    state2: dict = {}
    wd.queue_events(state2, [{"key": "p", "severity": "critical", "text": "perm"}], NOW)

    def perm_send(token, chat_id, text):
        err = RuntimeError("Bot API 403: Forbidden")
        setattr(err, "permanent", True)
        raise err

    wd.dispatch_pending(state2, token=TOKEN, chat_id="-1", now_ts=NOW, send_fn=perm_send)
    assert state2["pending"][0]["next_attempt_at"] == pytest.approx(NOW + 900.0)


def test_watchdog_end_to_end_with_state_file_and_retry(tmp_path, monkeypatch):
    env_file = tmp_path / "edz-lite.env"
    env_file.write_text(f"TG_SENDER_4_TOKEN={TOKEN}\n", encoding="utf-8")
    state_file = tmp_path / "watchdog-state.json"
    snap = {"value": snapshot_running()}
    sent: list[str] = []
    failures = {"n": 0}

    def fake_send(token, chat_id, text, timeout=15.0):
        assert token == TOKEN
        assert chat_id == "-1004306762566"
        if failures["n"] > 0:
            failures["n"] -= 1
            raise RuntimeError(f"network down for token {token}")
        sent.append(text)
        return {"ok": True, "message_id": 1}

    monkeypatch.setattr(wd, "inspect_container", lambda *a, **k: dict(snap["value"]))
    monkeypatch.setattr(wd, "send_telegram", fake_send)

    base_args = [
        "--container", "edz-lite",
        "--env-file", str(env_file),
        "--state-file", str(state_file),
        "--disk-path", str(tmp_path),
        "--disk-min-gb", "0",
    ]
    args = wd.build_parser().parse_args(base_args)

    # First run: running container, first observation records state only.
    result = wd.run_watchdog(args, now_ts=NOW)
    assert result["running"] is True
    assert result["new_events"] == []
    assert result["dispatch"]["sent"] == 0
    assert state_file.is_file()
    assert json.loads(state_file.read_text(encoding="utf-8"))["container_running"] is True

    # Container dies; Telegram fails on the first attempt -> event stays queued.
    snap["value"] = snapshot_down()
    failures["n"] = 1
    result = wd.run_watchdog(args, now_ts=NOW + 60)
    assert len(result["new_events"]) == 1
    assert result["dispatch"]["failed"] == 1
    assert result["pending_after"] == 1
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert len(saved["pending"]) == 1
    assert TOKEN not in saved["pending"][0]["last_error"]
    assert sent == []

    # Next tick after backoff: retry succeeds, no duplicate event queued.
    result = wd.run_watchdog(args, now_ts=NOW + 60 + 61)
    assert result["new_events"] and result["new_events"][0].startswith("watchdog:down:")
    assert result["dispatch"]["sent"] == 1
    assert result["pending_after"] == 0
    assert len(sent) == 1
    assert "KHÔNG chạy" in sent[0]

    # Yet another tick while still down same day: nothing new is sent.
    result = wd.run_watchdog(args, now_ts=NOW + 60 + 130)
    assert result["dispatch"]["sent"] == 0
    assert result["pending_after"] == 0
    assert len(sent) == 1

    # Dry run never rewrites the state file.
    before = state_file.read_text(encoding="utf-8")
    dry_args = wd.build_parser().parse_args(base_args + ["--dry-run"])
    snap["value"] = snapshot_running(started_at="2026-12-19T11:00:00Z")
    wd.run_watchdog(dry_args, now_ts=NOW + 60 + 200)
    assert state_file.read_text(encoding="utf-8") == before
    assert len(sent) == 1


def test_watchdog_disabled_notify_keeps_pending(tmp_path, monkeypatch):
    state_file = tmp_path / "watchdog-state.json"
    monkeypatch.setattr(wd, "inspect_container", lambda *a, **k: snapshot_down())
    args = wd.build_parser().parse_args([
        "--state-file", str(state_file),
        "--env-file", str(tmp_path / "missing.env"),
        "--disk-min-gb", "0",
    ])
    old_env = {k: v for k, v in __import__("os").environ.items() if k.startswith(("EDZ_LITE_NOTIFY", "TG_SENDER"))}
    for key in list(old_env):
        monkeypatch.delenv(key, raising=False)
    result = wd.run_watchdog(args, now_ts=NOW)
    assert result.get("notify_disabled") is True
    assert result["pending_after"] == 1
    assert result["dispatch"] == {"sent": 0, "failed": 0, "deferred": 0}
